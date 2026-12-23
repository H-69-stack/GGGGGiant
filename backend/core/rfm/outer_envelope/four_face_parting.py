import numpy as np
from scipy.interpolate import make_interp_spline
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.Geom import Geom_BSplineSurface
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt, gp_Trsf

from .tube_diagonal import bounds, connected_wires, subshapes, terminal_faces

def outer_loop(wire, deflection):
    it=BRepTools_WireExplorer(wire)
    coords=[]
    while it.More():
        e=it.Current()
        c=BRepAdaptor_Curve(e)
        s=GCPnts_QuasiUniformDeflection(c,deflection)
        if s.IsDone() and s.NbPoints()>1:
            pts=[s.Value(i).Coord() for i in range(1,s.NbPoints()+1)]
        else:
            pts=[c.Value(u).Coord() for u in np.linspace(c.FirstParameter(),c.LastParameter(),31)]
        if e.Orientation()==TopAbs_REVERSED:
            pts.reverse()
        coords.extend(pts)
        it.Next()
    if len(coords)<4:
        raise ValueError("原始截面没有可用于重建的闭合曲线。")
    pts=np.array(coords)
    pts=pts[np.r_[True,np.linalg.norm(np.diff(pts,axis=0),axis=1)>1e-8]]
    if len(pts)<=5 or np.linalg.norm(pts[-1]-pts[0])>=.05:
        raise ValueError("原始截面轮廓存在开放边界，无法重建。")
    pts[-1]=pts[0]
    return pts

def area(face):
    q=GProp_GProps()
    BRepGProp.SurfaceProperties_s(face,q)
    return q.Mass()

def cap_equation(face):
    plane=BRepAdaptor_Surface(face).Plane()
    normal=np.array(plane.Axis().Direction().Coord())
    location=np.array(plane.Location().Coord())
    if abs(normal[0])<.4:
        raise ValueError("端盖与管件轴向的夹角无法用于四面重建。")
    return np.array([normal@location/normal[0],-normal[1]/normal[0],-normal[2]/normal[0]])

def cap_outline(faces):
    index=TopTools_IndexedMapOfShape()
    occurrences={}
    for face in faces:
        for edge in subshapes(face,TopAbs_EDGE):
            key=index.Add(edge)
            occurrences[key]=occurrences.get(key,0)+1
    boundary=[index.FindKey(i) for i,count in occurrences.items() if count==1]
    wires=connected_wires(boundary,1e-5)
    if len(wires)!=1 or not BRep_Tool.IsClosed_s(wires[0]):
        raise ValueError("原端盖的共面区域未形成一条完整的外轮廓。")
    return wires[0]

def terminal_data(solid):
    limits=bounds(solid)
    transverse=min(limits[i+3]-limits[i] for i in (1,2))
    corners=np.array([[1.,y,z] for y in (limits[1],limits[4]) for z in (limits[2],limits[5])])
    caps=[]
    for group in terminal_faces(solid,0,limits,transverse):
        planar=[face for face,*_ in group if BRepAdaptor_Surface(face).GetType()==GeomAbs_Plane]
        if not planar:
            raise ValueError("四面重建需要两块可识别的平面端盖。")
        # A capped tube may preserve separate planar annular patches around the fill.
        # Use the dominant support plane and all topologically adjacent coplanar patches.
        support = max(planar, key=area)
        equation = cap_equation(support)
        coincident = [face for face in planar if np.max(np.abs(corners @ (cap_equation(face) - equation)))
                      <= max(1e-5, 1e-6 * transverse)]
        # Previously filled tubes can still carry spline patches along the rim.
        # Test their whole extent normal to the cap, even for inclined end planes.
        to_plane = gp_Trsf()
        to_plane.SetTransformation(BRepAdaptor_Surface(support).Plane().Position())
        for face, _, _ in group:
            if BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane:
                continue
            extent = bounds(BRepBuilderAPI_Transform(face, to_plane, False).Shape())
            if max(abs(extent[2]), abs(extent[5])) <= .001:
                coincident.append(face)
        caps.append((equation, cap_outline(coincident), len(coincident) > 1))
    return caps


def rim_distance(points, outline):
    starts = outline[:-1]
    segments = np.diff(outline, axis=0)
    lengths_sq = np.maximum(np.sum(segments * segments, axis=1), 1e-20)
    largest = 0.
    for point in points:
        delta = point - starts
        t = np.clip(np.sum(delta * segments, axis=1) / lengths_sq, 0., 1.)
        distances = np.linalg.norm(delta - t[:, None] * segments, axis=1)
        largest = max(largest, float(distances.min()))
    return largest


def check_end_outlines(source, result, axis):
    # Radial wall probes start inside the tube and can miss a notch at the cap.
    motion = rotation_to_x(axis)
    source_caps, result_caps = [
        terminal_data(BRepBuilderAPI_Transform(shape, motion, False).Shape())
        for shape in (source, result)
    ]
    errors = []
    for index, (before, after) in enumerate(zip(source_caps, result_caps, strict=True), 1):
        original = outer_loop(before[1], .0002)
        rebuilt = outer_loop(after[1], .0002)
        gap = max(rim_distance(original, rebuilt), rim_distance(rebuilt, original))
        # Use the same relative mismatch limit as the section-to-seam check.
        limit = .01 * min(np.ptp(original[:, 1]), np.ptp(original[:, 2]))
        if gap > limit:
            raise ValueError(f"第 {index} 个端口外轮廓偏差 {gap:.4f} mm，请检查管口是否有局部缺口。")
        errors.append(gap)
    return errors

def curve_brackets(edge):
    g=BRepAdaptor_Curve(edge)
    times=np.linspace(g.FirstParameter(),g.LastParameter(),12)
    points=np.array([g.Value(x).Coord() for x in times])
    return g,times,points

def point_on_track(curves,coeff,end=False):
    c,a,b=coeff
    n=np.array([1.,-a,-b])
    if end:
        candidates=[p for _,_,pts in curves for p in (pts[0],pts[-1])]
        point=min(candidates,key=lambda p:abs(n@p-c)).copy()
        if abs(n@point-c)>.01:
            raise ValueError("分型线没有到达原端盖平面。")
    else:
        points=[]
        for curve,params,samples in curves:
            offsets=samples@n-c
            for i in range(len(offsets)-1):
                if offsets[i]*offsets[i+1]>0 or abs(offsets[i]-offsets[i+1])<1e-11:
                    continue
                left,right=params[i:i+2]
                rising=offsets[i+1]>offsets[i]
                for _ in range(39):
                    mid=(left+right)*.5
                    point=np.array(curve.Value(mid).Coord())
                    if (n@point<c)==rising:
                        left=mid
                    else:
                        right=mid
                point=np.array(curve.Value((left+right)/2).Coord())
                if not any(np.linalg.norm(p-point)<1e-5 for p in points):
                    points.append(point)
        if len(points)!=1:
            raise ValueError("某个截面与分型线有多交点或无交点，无法一一对应。")
        point = points[0]
    point[0]=c+a*point[1]+b*point[2]
    return point

def plane_at(e):
    c,a,b=e
    return gp_Pln(gp_Pnt(c,0,0),gp_Dir(1,-a,-b))

def cut_profile(solid,coef,deflection):
    sec=BRepAlgoAPI_Section(solid,plane_at(coef))
    if not sec.IsDone():
        raise RuntimeError('Failed open cascade section')
    candidates=connected_wires(subshapes(sec.Shape(),TopAbs_EDGE),1e-5)
    closed=[wire for wire in candidates if BRep_Tool.IsClosed_s(wire)]
    if len(closed)!=1:
        raise ValueError("四面重建需要每个截面都只有一条封闭的外轮廓。")
    return outer_loop(closed[0],deflection)

def split_profile(points, seams, num_u, *, mirror_plane=None):
    yz=points[:,1:]
    if np.sum(yz[:-1,0]*yz[1:,1]-yz[1:,0]*yz[:-1,1]) < 0:
        points=points[::-1]
    p0=points[:-1]
    edge=np.diff(points,axis=0)
    length=np.linalg.norm(edge,axis=1)
    cumulative=np.r_[0.,np.cumsum(length)]
    circumference=cumulative[-1]
    positions=[]
    corrections=[]
    points_on_profile=[]
    shared = next((k for k in (1,2) if abs(seams[0,k]-seams[1,k]) < 2e-5), None)
    fixed = None
    if shared is not None:
        coordinate = seams[:,shared].mean()
        good = np.abs(edge[:,shared]) > 1e-12
        paired = np.full(len(edge),np.nan)
        paired[good]=(coordinate-p0[good,shared])/edge[good,shared]
        fixed = np.isfinite(paired) & (paired>=0) & (paired<=1)
    for query in seams:
        vertex = None
        projections=np.clip(np.sum((query-p0)*edge,axis=1)/length**2,0,1)
        errors=np.linalg.norm(p0+projections[:,None]*edge-query,axis=1)
        near=int(np.argmin(errors))
        if fixed is not None and fixed.any():
            ixs=np.flatnonzero(fixed)
            hit = p0[ixs]+paired[ixs,None]*edge[ixs]
            error = np.linalg.norm(hit-query,axis=1)
            idx=int(np.argmin(error))
            if error[idx] <= .05:
                near=int(ixs[idx])
                projections[near]=paired[near]
                errors[near]=error[idx]
                vertex=hit[idx]
        corrections.append(float(errors[near]))
        projected=p0[near]+projections[near]*edge[near]
        if vertex is None:
            vertex=projected if errors[near]>.0025 else query
        points_on_profile.append(vertex)
        positions.append(cumulative[near]+projections[near]*length[near])
    guided_seams = seams
    seams=np.array(points_on_profile)
    if mirror_plane is not None:
        # The fitted side faces share mirrored transverse seam coordinates.
        # Recompute X from the section plane so the end curves remain planar.
        c, a, b = mirror_plane
        y = float(seams[:, 1].mean())
        half_height = (seams[0, 2] - seams[1, 2]) / 2
        seams[:, 1] = y
        seams[:, 2] = (half_height, -half_height)
        seams[:, 0] = c + a * y + b * seams[:, 2]
        corrections.extend(np.linalg.norm(seams - guided_seams, axis=1))
    cbase=np.r_[cumulative[:-1],cumulative+circumference]
    ring=np.vstack([points[:-1],points])
    chunks=[]
    for i in range(2):
        start,end=positions[i],positions[1-i]
        if end<=start:
            end+=circumference
        bag=ring[(cbase>start)&(cbase<end)]
        knots=np.vstack([seams[i],bag,seams[1-i]])
        distance=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(knots,axis=0),axis=1))]
        target=np.linspace(0,distance[-1],num_u)
        chunks.append(np.stack([np.interp(target,distance,knots[:,k]) for k in range(3)],axis=1))
    return chunks,max(corrections)

def occ_knots(knots):
    good,mults=np.unique(knots,return_counts=True)
    k=TColStd_Array1OfReal(1,len(good))
    m=TColStd_Array1OfInteger(1,len(good))
    for i,(a,b) in enumerate(zip(good,mults),1):
        k.SetValue(i,float(a)); m.SetValue(i,int(b))
    return k,m

def surf(states, params, short_spans):
    a=make_interp_spline(np.linspace(0,1,states.shape[1]),states.swapaxes(0,1),k=3)
    first, last = short_spans
    inner = slice(int(first), len(params) - int(last))
    b = make_interp_spline(params[inner], a.c[:, inner, :].swapaxes(0, 1), k=3)
    data = b.c.swapaxes(0, 1)
    axial_knots = b.t
    # A cap can include a thin planar ledge. A short separate knot span keeps
    # that rim at the end without pulling the longer neighboring wall inward.
    if first:
        cap, adjacent = a.c[:, 0, :], data[:, 0, :]
        lead = np.stack([cap + (adjacent - cap) * fraction for fraction in (0, 1/3, 2/3)], axis=1)
        data = np.concatenate((lead, data), axis=1)
        axial_knots = np.r_[np.repeat(params[0], 4), axial_knots[1:]]
    if last:
        cap, adjacent = a.c[:, -1, :], data[:, -1, :]
        tail = np.stack([adjacent + (cap - adjacent) * fraction for fraction in (1/3, 2/3, 1)], axis=1)
        data = np.concatenate((data, tail), axis=1)
        axial_knots = np.r_[axial_knots[:-1], np.repeat(params[-1], 4)]
    poles=TColgp_Array2OfPnt(1,data.shape[0],1,data.shape[1])
    for i,row in enumerate(data,1):
        for j,pt in enumerate(row,1):
            poles.SetValue(i,j,gp_Pnt(*pt))
    uk,um=occ_knots(a.t)
    vk,vm=occ_knots(axial_knots)
    return Geom_BSplineSurface(poles,uk,vk,um,vm,3,3)

def edge_plane_distance(edge,coef):
    c,a,b=coef
    adapt=BRepAdaptor_Curve(TopoDS.Edge_s(edge))
    t=adapt.FirstParameter()*.5+adapt.LastParameter()*.5
    x,y,z=adapt.Value(t).Coord()
    return abs(x-c-a*y-b*z)

def assemble_walls_and_caps(left,right,caps):
    walls=[]
    for surface in (left,right):
        found=BRepBuilderAPI_MakeFace(surface,1e-7)
        if not found.IsDone():
            raise ValueError("未能从拟合曲面建立完整的外壁面。")
        walls.append(found.Face())
    ends=[]
    for coef, _, _ in caps:
        edges=[TopoDS.Edge_s(min(list(subshapes(f,TopAbs_EDGE)),key=lambda e:edge_plane_distance(e,coef))) for f in walls]
        if max(edge_plane_distance(e,coef) for e in edges)>=1e-7:
            raise ValueError("拟合的端边没有落在原端盖平面上。")
        cap_wire=BRepBuilderAPI_MakeWire(*edges)
        if not cap_wire.IsDone():
            raise ValueError("两片外壁无法组成连续的端盖轮廓。")
        cap=BRepBuilderAPI_MakeFace(plane_at(coef),cap_wire.Wire(),True)
        if not cap.IsDone():
            raise ValueError("无法使用原端盖平面封闭拟合的外壁。")
        ends.append(cap.Face())
    join=BRepBuilderAPI_Sewing(1e-6,True,True,True,False)
    for f in walls+ends:
        join.Add(f)
    join.Perform()
    sewed=join.SewedShape()
    if sewed.IsNull() or sewed.ShapeType()!=TopAbs_SHELL or join.NbFreeEdges() or join.NbMultipleEdges():
        raise ValueError("四张曲面缝合后没有形成单一闭合壳体。")
    builder=BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(sewed))
    if not builder.IsDone():
        raise ValueError("未能从闭合曲面创建单一实体。")
    candidate=builder.Solid()
    if not BRepLib.OrientClosedSolid_s(candidate) or len(list(subshapes(candidate,TopAbs_FACE)))!=4:
        raise ValueError("拟合结果未形成可定向的四面实体。")
    if not BRepCheck_Analyzer(candidate).IsValid():
        BRepLib.SameParameter_s(candidate,1e-6,True)
    if not BRepCheck_Analyzer(candidate).IsValid():
        raise ValueError("两张外壁曲面和两张端盖已缝合，但未通过封闭实体检查。")
    return candidate

def rotation_to_x(axis):
    order=[axis,(axis+1)%3,(axis+2)%3]
    values=np.zeros((3,4))
    values[:, :3]=np.eye(3)[order]
    motion=gp_Trsf()
    motion.SetValues(*values.reshape(-1))
    return motion

def build_four_face(solid, wires, axis, progress=None, *, mirror_seams=False):
    """Rebuild two bicubic wall faces joined by shared seam edges and two plane caps.

    The input cap planes and sampled section/seam correspondence are retained.
    Report the fitting density and station-to-contour matching residual.
    """
    if len(wires)!=2 or axis not in (0,1,2):
        raise ValueError("四面重建需要两条完整分型线及有效的管件轴向。")
    motion = rotation_to_x(axis)
    local = BRepBuilderAPI_Transform(solid,motion,False).Shape()
    tracks=[BRepBuilderAPI_Transform(w,motion,False).Shape() for w in wires]
    curves=[[curve_brackets(TopoDS.Edge_s(e)) for e in subshapes(wire,TopAbs_EDGE)] for wire in tracks]
    if any(not track for track in curves):
        raise ValueError("无法读取分型线的曲线几何。")
    caps=terminal_data(local)
    lhs,rhs=[cap[0] for cap in caps]
    if rhs[0]-lhs[0] <= 0:
        raise ValueError("无法建立两端原始端盖之间的截面。")
    stations=65
    vals=np.unique(np.r_[np.linspace(0,1,stations),.0005,.0015,.004,.008,.992,.996,.9985,.9995])
    transverse_samples = 129
    samples = {}
    thin_section_source = local

    def sample(t):
        if t not in samples:
            end = t in (0., 1.)
            coefficients = (1 - t) * lhs + t * rhs
            if end:
                profile = outer_loop(caps[int(t)][1], .0015)
                profile[:, 0] = coefficients[0] + coefficients[1] * profile[:, 1] + coefficients[2] * profile[:, 2]
            else:
                thin = min(t, 1 - t) < .0001
                profile = cut_profile(thin_section_source if thin else local, coefficients, .0008 if thin else .0015)
            seams = np.array([point_on_track(track, coefficients, end) for track in curves])
            halves, drift = split_profile(profile, seams, transverse_samples,
                                          mirror_plane=coefficients if mirror_seams else None)
            match_radius = .01 * min(np.ptp(profile[:, 1]), np.ptp(profile[:, 2]))
            if drift > match_radius:
                raise ValueError(f"截面参数 {t:.7f} 处分型线偏离原外轮廓 {drift:.6f} mm，无法建立对应关系。")
            samples[t] = np.array(halves), drift
        return samples[t]

    short_spans = [False, False]
    for end in (0, 1):
        if not caps[end][2]:
            continue
        inward = 2e-5 if end == 0 else -2e-5
        try:
            cap, _ = sample(float(end))
            near, _ = sample(end + inward)
            farther, _ = sample(end + 2 * inward)
        except ValueError:
            # Near a rim the section algorithm may need synchronized edge
            # curves from an OCCT STEP round trip to close the tiny contour.
            if thin_section_source is local:
                from .engine import read_step_buffer, write_step
                thin_section_source = read_step_buffer(write_step(local))
            try:
                cap, _ = sample(float(end))
                near, _ = sample(end + inward)
                farther, _ = sample(end + 2 * inward)
            except ValueError:
                continue
        gap = np.max(np.linalg.norm((cap - near)[:, :, 1:], axis=2))
        slice_shift = np.max(np.linalg.norm((near - farther)[:, :, 1:], axis=2))
        if gap > max(.05, 5 * slice_shift):
            short_spans[end] = True
            vals = np.unique(np.r_[vals, end + inward])
    if any(short_spans):
        transverse_samples = 385
        samples.clear()
        near_end = np.array([.001, .002, .0025, .0032, .0055, .01, .014, .025, .031, .035, .038, .046])
        vals = np.unique(np.r_[vals, near_end, 1 - near_end])

    side=[[],[]]
    seam_samples_error=0.0
    for index,v in enumerate(vals):
        if progress and index%12==0:
            progress(f"正在按分型线重建两片外壁曲面（{index+1}/{len(vals)} 个截面）…")
        halves, drift = sample(v)
        seam_samples_error=max(seam_samples_error,drift)
        for dest,half in zip(side,halves):
            dest.append(half)
    surfaces=[surf(np.array(mesh), vals, short_spans) for mesh in side]
    reconstructed=assemble_walls_and_caps(*surfaces,caps)
    output = TopoDS.Solid_s(BRepBuilderAPI_Transform(reconstructed,motion.Inverted(),False).Shape())
    return output, four_face_wires(output, wires, axis), {
        "fit_station_count": len(vals),
        "fit_transverse_points_per_wall": transverse_samples,
        "fit_seam_projection_residual_mm": seam_samples_error,
        "fit_localized_end_transition": any(short_spans),
    }


def four_face_wires(solid, guides, axis):
    """Read the two actual shared wall edges, ordered to match the guides."""
    faces = [TopoDS.Face_s(face) for face in subshapes(solid, TopAbs_FACE)]
    if len(faces) != 4:
        raise ValueError("未能读回四面实体。")
    walls = [face for face in faces if BRepAdaptor_Surface(face).GetType() != GeomAbs_Plane]
    if len(walls)!=2:
        raise ValueError("四面实体未保留两张非平面外壁。")
    other_edges = list(subshapes(walls[1], TopAbs_EDGE))
    shared = []
    for edge in subshapes(walls[0], TopAbs_EDGE):
        if any(edge.IsSame(other) for other in other_edges) and not any(edge.IsSame(previous) for previous in shared):
            shared.append(TopoDS.Edge_s(edge))
    if len(shared) != 2:
        raise ValueError("未能确认四面实体上两条共享的纵向边。")

    extent = bounds(solid)
    length = extent[axis + 3] - extent[axis]
    if any(bounds(edge)[axis + 3] - bounds(edge)[axis] < .65 * length for edge in shared):
        raise ValueError("两条共享边未沿轴向贯通侧壁。")
    middle_plane = np.array([(extent[axis] + extent[axis + 3]) / 2, 0., 0.])
    motion = rotation_to_x(axis)
    guide = BRepBuilderAPI_Transform(guides[0], motion, False).Shape()
    curves = [curve_brackets(TopoDS.Edge_s(edge)) for edge in subshapes(guide, TopAbs_EDGE)]
    midpoint = point_on_track(curves, middle_plane)

    def distance_to_first(edge):
        transformed = TopoDS.Edge_s(BRepBuilderAPI_Transform(edge, motion, False).Shape())
        return np.linalg.norm(point_on_track([curve_brackets(transformed)], middle_plane) - midpoint)

    shared.sort(key=distance_to_first)
    shared_wires = []
    for edge in shared:
        builder = BRepBuilderAPI_MakeWire(edge)
        if not builder.IsDone():
            raise ValueError("无法将实体真实分界边用于预览。")
        shared_wires.append(builder.Wire())
    return shared_wires

