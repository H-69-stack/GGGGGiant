<template>
  <div class="rfm-shell">
    <el-alert
      v-if="!canOperate"
      :title="props.operation === 'shaping'
        ? '请先在「加载数据」页面加载工艺设计，或直接在下方上传 .stp / .step 原始管件模型'
        : '请先在「加载数据」页面选择并加载工艺设计'"
      type="warning"
      :closable="false"
      style="margin-bottom: 12px"
    />
    <el-alert
      v-else-if="props.operation === 'shaping' && shapingSourceError && !shapingUploadId"
      :title="shapingSourceError"
      type="error"
      :closable="false"
      style="margin-bottom: 12px"
    />

    <!-- Shaping direct STEP upload card (always accessible so user can upload/override STEP) -->
    <el-card v-if="props.operation === 'shaping'" class="section-card">
      <template #header>
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px">
          <span>源 STEP 模型（外壁型腔 &amp; 芯轴成型专用）</span>
          <el-tag type="success" size="small">统一对齐坐标：小径端原点 O · 大径端 +X · 对称面 xOy</el-tag>
        </div>
      </template>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <el-upload
          :show-file-list="false"
          :auto-upload="false"
          accept=".stp,.step"
          :disabled="shapingUploading || generating"
          :on-change="onShapingStepPick"
        >
          <el-button type="primary" plain size="small" :loading="shapingUploading">
            {{ shapingUploading ? '上传解析中...' : (shapingUploadName || rfmStore.hasSession ? '上传 / 覆盖源 STEP' : '选择 .stp / .step 文件') }}
          </el-button>
        </el-upload>
        <el-tag v-if="shapingUploadName" type="success" size="small">
          已上传覆盖：{{ shapingUploadName }}
        </el-tag>
        <el-tag v-else-if="rfmStore.hasSession && designSourceName" type="info" size="small">
          当前关联源文件：{{ designSourceName }}
        </el-tag>
        <el-tag v-if="shapingCacheTag" :type="shapingCacheTag.type" size="small" effect="plain">
          {{ shapingCacheTag.text }}
        </el-tag>
        <span class="entity-route-hint">
          直接基于原始 STEP 管件外壁提取与分型重建；若当前设计未关联原始 STEP 或原件为 STL，请在本页直接上传 .stp / .step 文件。
        </span>
      </div>
    </el-card>

    <!-- Data summary -->
    <el-card v-if="rfmStore.hasSession" class="section-card">
      <template #header><span>已加载工艺设计</span></template>
      <el-descriptions :column="3" border size="small">
        <el-descriptions-item label="工艺名称">{{ rfmStore.displayName }}</el-descriptions-item>
        <el-descriptions-item label="车种规格">{{ rfmStore.vehicleSpec }}</el-descriptions-item>
        <el-descriptions-item label="抽管方式">{{ rfmStore.ppMethod }}</el-descriptions-item>
        <el-descriptions-item label="管件号">{{ rfmStore.tubeNumber }}</el-descriptions-item>
        <el-descriptions-item label="中心线长度">{{ rfmStore.centerlineLength?.toFixed(1) }} mm</el-descriptions-item>
        <el-descriptions-item label="壁厚数据">{{ rfmStore.wallThicknessData.length }} 条</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- Process design params display -->
    <el-card v-if="rfmStore.hasSession && showParams" class="section-card">
      <template #header><span>工艺设计参数</span></template>
      <el-descriptions :column="3" border size="small">
        <el-descriptions-item label="L1 (扩口段长度)">{{ rfmStore.L1?.toFixed(1) }} mm</el-descriptions-item>
        <el-descriptions-item label="T3 (壁厚)">{{ rfmStore.T3?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D1 (扩口段大径)">{{ rfmStore.D1?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D2 (TP抽段小径)">{{ rfmStore.D2?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D3 (直线段直径)">{{ rfmStore.D3?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="L4 (直线段长度)">{{ rfmStore.L4?.toFixed(1) }} mm</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- Operation config (slot) -->
    <el-card
      v-if="canOperate"
      class="section-card"
      v-loading="generating"
      :element-loading-text="generatingStage"
      element-loading-background="rgba(255,255,255,0.85)"
    >
      <template #header><span>操作参数</span></template>
      <el-alert
        v-if="analysisAlarms.length"
        :title="`测量报警：发现 ${analysisAlarms.length} 条异常，测量结果已标记“需复核”`"
        type="error"
        :closable="false"
        show-icon
        style="margin-bottom:10px"
        data-testid="rfm-measurement-alarms"
      >
        <div v-for="(alarm, idx) in analysisAlarms" :key="`${alarm.code || 'ALARM'}-${alarm.side || ''}-${idx}`" class="rfm-alarm-line">
          <strong>{{ alarm.title || '测量异常报警' }}</strong><span>：{{ alarm.reason }}</span>
        </div>
      </el-alert>
      <el-alert v-if="analysisWarnings" :title="analysisWarnings" type="warning" :closable="false" style="margin-bottom:12px" />
      <div v-if="props.operation === 'flattening' || props.operation === 'bending'" class="entity-route-row">
        <span class="entity-route-label">3 面实体输出</span>
        <el-tag type="success" size="small">原生光滑 3 面（无分型线）</el-tag>
        <span class="entity-route-hint">已预处理至标准坐标系（小径端原点、大径端 +X、关于 xOy 面对称），直接输出 3 面连续闭合实体（2 端面 + 1 完整侧壁）。</span>
      </div>
      <div v-else-if="props.operation === 'shaping'" class="entity-route-row">
        <span class="entity-route-label">成型算法</span>
        <el-tag type="success" size="small">3 面连续外径型腔 + 3 面整面芯轴（无分型线）</el-tag>
        <span class="entity-route-hint">一次同步输出 3 面连续外径型腔实体与 3 面周期连续侧壁芯轴，共享对齐坐标系并执行拓扑、轮廓与等斜度自检。</span>
      </div>
      <div v-else-if="props.operation === 'belling'" class="entity-route-row">
        <span class="entity-route-label">原生实体输出</span>
        <el-tag type="success" size="small">3 面精确回转芯轴 + 3 面光滑回转型腔（无分型线）</el-tag>
        <span class="entity-route-hint">已统一对齐至标准 X 轴坐标系（小径端原点 O、大径端 +X、关于 xOy 对称），原生直出 3 面芯轴与 3 面型腔。</span>
      </div>
      <div v-else class="entity-route-row">
        <span class="entity-route-label">实体化路线</span>
        <el-select v-model="entityRoute" size="small" style="width: 230px" @change="onRouteChange">
          <el-option v-for="opt in routeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
        </el-select>
        <span class="entity-route-hint">{{ routeHint }}</span>
      </div>
      <slot
        :config="config"
        :flattening-defaults="flatteningDefaults"
        :generate-blocked="generateBlocked"
        :block-reason="blockReason"
      />
      <MoldOutputOptions :config="config" />
      <div style="margin-top:12px; display:flex; gap:8px">
        <el-button type="primary" @click="handleGenerate(false)" :loading="generating" :disabled="generateBlocked">
          {{ generating ? '模型生成中...' : (props.operation === 'belling' ? '生成芯轴与型腔' : props.operation === 'shaping' ? '生成外径型腔与芯轴' : '生成模型') }}
        </el-button>
        <el-button v-if="sessionReady" @click="regenerate" :loading="generating" :disabled="generateBlocked">
          {{ generating ? '重新生成中...' : '重新生成' }}
        </el-button>
      </div>
    </el-card>

    <!-- Result -->
    <el-card v-if="sessionReady" class="section-card">
      <template #header><span>生成结果<span v-if="rfmStore.tubeNumber"> · {{ rfmStore.tubeNumber }}</span><span v-if="sourcePart"> · 源件 {{ sourcePart }}</span></span></template>
      <el-alert v-if="configChanged" title="参数已修改，请重新生成后再保存或下载" type="warning" :closable="false" />
      <el-alert
        v-if="props.operation === 'bending' && resultInfo.bend_report?.monotonic && !resultInfo.bend_report.monotonic.is_monotonic"
        :type="resultInfo.bend_report.monotonic.truncated ? 'error' : 'warning'"
        :closable="false"
        show-icon
        style="margin-bottom:10px"
        :title="monotonicAlertTitle(resultInfo.bend_report)"
        :description="resultInfo.bend_report.monotonic.message"
      />
      <el-alert
        v-if="props.operation === 'bending' && resultInfo.bend_report?.isocline_fix?.warning"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom:10px"
        title="四线保凸/保凹拟合预警"
        :description="resultInfo.bend_report.isocline_fix.warning"
      />
      <el-alert
        v-if="props.operation === 'bending' && resultInfo.bend_report?.isocline_fix?.applied"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom:10px"
        :title="`四线保凸/保凹光滑约束已生效（${resultInfo.bend_report.isocline_fix.convexity_label || ''}）`"
        :description="`四线最大回折角 ${Number(resultInfo.bend_report.isocline_fix.before_max_drop_deg).toFixed(2)}° → ${Number(resultInfo.bend_report.isocline_fix.after_max_drop_deg).toFixed(2)}°${resultInfo.bend_report.isocline_fix.max_spine_xy_dev_mm !== undefined ? `；主体脊线最大横向拟合修正 ${Number(resultInfo.bend_report.isocline_fix.max_spine_xy_dev_mm).toFixed(2)} mm` : ''}；最大半径微调 ${signedFmt(resultInfo.bend_report.isocline_fix.max_delta_r_mm)} mm（周长 ${signedFmt(resultInfo.bend_report.isocline_fix.max_delta_p_mm)} mm）。`"
      />
      <el-alert
        v-if="props.operation === 'bending' && resultInfo.bend_report?.centerline_warning"
        type="warning"
        :closable="false"
        show-icon
        style="margin-bottom:10px"
        title="压弯中心线回退提示"
        :description="resultInfo.bend_report.centerline_warning"
      />
      <el-alert
        v-if="props.operation !== 'belling' && entityInfo && entityInfo.applied"
        type="success"
        :closable="false"
        style="margin-bottom:10px"
        :title="entityInfo.route === 'native' || entityInfo.route === 'outer_envelope'
          ? `已生成原生光滑实体：${entityInfo.faces} 面 / ${entityInfo.solids} 实体${entityInfo.parting_edges > 0 ? ` / 分型边 ${entityInfo.parting_edges} 条` : ''} / ${entityInfo.valid ? '实体有效' : '实体无效'}；体积 ${fmtVolume(entityInfo.volume_after)} mm³`
          : `已实体化：路线 ${entityInfo.route}；${entityInfo.faces} 面 / ${entityInfo.solids} 实体${entityInfo.parting_edges > 0 ? ` / 分型边 ${entityInfo.parting_edges} 条` : ''} / ${entityInfo.valid ? '实体有效' : '实体无效'}；体积 ${fmtVolume(entityInfo.volume_after)} mm³（原 ${fmtVolume(entityInfo.volume_before)} mm³）`"
        :description="entityDetail(entityInfo)"
      />
      <el-alert
        v-else-if="entityInfo && entityInfo.error"
        type="warning"
        :closable="false"
        style="margin-bottom:10px"
        :title="`实体化未生效（保留原模型）：${entityInfo.error}`"
      />
      <p v-if="resultInfo.mold_info && (props.operation !== 'belling' || activePreviewTab === 'mold')">模体 XYZ：{{ resultInfo.mold_info.size_xyz_mm.map(v => v.toFixed(1)).join(' × ') }} mm；最小单侧余量：{{ resultInfo.mold_info.minimum_margin_mm.toFixed(2) }} mm。</p>
      <p v-if="resultInfo.section_summary">
        截面/模型来源：{{ resultInfo.section_summary.source }}
        <template v-if="resultInfo.section_summary.stations">；原始站位：{{ resultInfo.section_summary.stations }} 个</template>
        <template v-if="resultInfo.section_summary.perimeter_offset_mm !== null && resultInfo.section_summary.perimeter_offset_mm !== undefined">；外径周长增量 ΔP：{{ Number(resultInfo.section_summary.perimeter_offset_mm).toFixed(2) }} mm</template>
        <template v-if="resultInfo.section_summary.major_axis">；自动锁定长轴：{{ String(resultInfo.section_summary.major_axis).toUpperCase() }} 向，固定长轴 A0：{{ Number(resultInfo.section_summary.fixed_major_axis_mm).toFixed(2) }} mm</template>
        <template v-if="resultInfo.section_summary.flattening_ratio !== null && resultInfo.section_summary.flattening_ratio !== undefined">；扁度 K：{{ Number(resultInfo.section_summary.flattening_ratio).toFixed(3) }}<template v-if="resultInfo.section_summary.default_k !== null && resultInfo.section_summary.default_k !== undefined">（默认 K_default：{{ Number(resultInfo.section_summary.default_k).toFixed(3) }}）</template></template>
        <template v-if="resultInfo.section_summary.press_axis">；压板方向：{{ String(resultInfo.section_summary.press_axis).toUpperCase() }}</template>
        <template v-if="resultInfo.section_summary.bend_percent !== null && resultInfo.section_summary.bend_percent !== undefined">；当前弯度：{{ resultInfo.section_summary.bend_percent }}%</template><template v-if="resultInfo.section_summary.large_end_straight_mm > 0 && resultInfo.section_summary.exclude_large_end_straight">；已剔除大端直管段：{{ Number(resultInfo.section_summary.large_end_straight_mm).toFixed(2) }} mm</template><template v-if="resultInfo.section_summary.model_length_mm > 0">；最终模型总长：{{ Number(resultInfo.section_summary.model_length_mm).toFixed(2) }} mm</template><template v-if="props.operation === 'bending' && resultInfo.bend_report?.belling_inheritance?.applied">；外径来源：继承扩口外径母线（全长 {{ Number(resultInfo.bend_report.belling_inheritance.cavity_length_mm).toFixed(1) }} mm，{{ resultInfo.bend_report.belling_inheritance.source === 'saved_belling_cavity' ? '复用已保存扩口型腔' : '同源自动提取' }}）+ 中心线拟合压弯</template><template v-if="props.operation === 'bending' && resultInfo.bend_report?.reference_mode === 'profile'">；基准链路：链路二（型线基准 · {{ resultInfo.bend_report.profile_info?.side_label || '自动' }}<template v-if="resultInfo.bend_report.profile_info?.min_wall_margin !== undefined">，内壁防自交裕度 {{ Number(resultInfo.bend_report.profile_info.min_wall_margin).toFixed(3) }}</template>）</template><template v-if="props.operation === 'bending' && resultInfo.bend_report?.centerline_source">；{{ resultInfo.bend_report?.reference_mode === 'profile' ? '型线来源' : '中心线来源' }}：{{ centerlineSourceLabel(resultInfo.bend_report.centerline_source) }}</template>。
      </p>
      <p v-if="resultInfo.section_summary?.full_axes_min_mm">生成截面 X/Y 全轴长范围：{{ resultInfo.section_summary.full_axes_min_mm.map(v => v.toFixed(3)).join(' / ') }} 至 {{ resultInfo.section_summary.full_axes_max_mm.map(v => v.toFixed(3)).join(' / ') }} mm。</p>
      <p v-if="resultInfo.quality">曲面自检：侧面接缝最大 {{ resultInfo.quality.max_lateral_seam_deg.toFixed(2) }}°、最小面面积 {{ resultInfo.quality.min_face_area_mm2.toFixed(2) }} mm²（{{ resultInfo.quality.status === 'ok' ? '通过' : '有提示' }}）。</p>
      <el-descriptions v-if="shapingMeasureRows.length" :column="2" border size="small" style="margin-bottom:12px">
        <el-descriptions-item v-for="m in shapingMeasureRows" :key="m.label" :label="m.label">{{ m.value }}</el-descriptions-item>
      </el-descriptions>
      <el-descriptions v-if="props.operation !== 'belling'" :column="2" border size="small" style="margin-bottom:12px">
        <el-descriptions-item label="顶点数">{{ resultInfo.vertices?.toLocaleString() }}</el-descriptions-item>
        <el-descriptions-item label="面数">{{ resultInfo.faces?.toLocaleString() }}</el-descriptions-item>
      </el-descriptions>

      <!-- 3D Preview — operations with paired models use two viewers -->
      <div v-if="resultInfo.model_kind === 'mold' && props.operation !== 'belling' && props.operation !== 'shaping'" class="viewer-wrap">
        <el-switch v-model="cutaway" active-text="剖开查看内部（仅影响预览）" />
        <StlViewer :key="previewKey" :url="previewUrl" :cutaway="cutaway" height="440" />
      </div>
      <div v-else-if="props.operation === 'shaping'">
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane v-if="resultInfo.model_kind === 'mold'" label="外部反切模具" name="mold">
            <div class="viewer-wrap">
              <el-switch v-model="cutaway" active-text="剖开查看内部（仅影响预览）" />
              <StlViewer v-if="activePreviewTab === 'mold'" :key="previewKey" :url="previewUrl" :cutaway="cutaway" height="440" />
            </div>
          </el-tab-pane>
          <el-tab-pane v-else label="外径型腔" name="outer">
            <div class="viewer-wrap">
              <OuterEnvelopeViewer
                v-if="sessionReady && envelopePreviewData && activePreviewTab === 'outer'"
                :preview-data="envelopePreviewData"
                height="440"
              />
              <StlViewer
                v-else-if="sessionReady && activePreviewTab === 'outer'"
                ref="outerViewerRef"
                :key="outerPreviewKey"
                :url="outerPreviewUrl"
                height="380"
              />
            </div>
          </el-tab-pane>
          <el-tab-pane label="成型芯轴" name="mandrel">
            <template v-if="hasMandrel">
              <el-alert
                v-if="entityMandrelInfo?.applied"
                type="success"
                :closable="false"
                style="margin-bottom:10px"
                :title="`成型芯轴已生成：${entityMandrelInfo.faces} 面 / ${entityMandrelInfo.side_faces || 1} 张周期连续侧壁 / 体积 ${fmtVolume(entityMandrelInfo.volume_after)} mm³`"
                :description="shapingMandrelDetail"
              />
              <div class="viewer-wrap">
                <OuterEnvelopeViewer
                  v-if="sessionReady && mandrelPreviewData && activePreviewTab === 'mandrel'"
                  :preview-data="mandrelPreviewData"
                  height="440"
                />
                <StlViewer
                  v-else-if="sessionReady && activePreviewTab === 'mandrel'"
                  :key="mandrelPreviewKey"
                  :url="mandrelPreviewUrl"
                  color="#e79b35"
                  height="440"
                />
              </div>
            </template>
            <el-alert
              v-else
              type="warning"
              :closable="false"
              :title="shapingMandrelError || '未能从源 STEP 提取贯通内腔，未生成成型芯轴'"
            />
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else-if="props.operation === 'belling'">
        <p v-if="mandrelInfo && activePreviewTab === 'mandrel'">
          芯轴：有效全长 {{ mandrelInfo.model_length_mm.toFixed(3) }} mm（基于扩口型腔等长生成）；首端直径 {{ mandrelInfo.diameters_mm[0].toFixed(3) }} mm；末端直径 {{ mandrelInfo.diameters_mm.at(-1).toFixed(3) }} mm；壁厚模式：{{ mandrelInfo.wall_thickness_source === 'constant' ? '扩口工作段统一壁厚' : '逐站壁厚数据（图1来源）' }}<template v-if="mandrelInfo.large_end_straight_mm > 0">；已剔除大端直管段 {{ mandrelInfo.large_end_straight_mm.toFixed(3) }} mm</template><template v-if="mandrelInfo.wall_thickness_validation?.regularization_available">；壁厚平台只读校验：最大偏差 {{ Number(mandrelInfo.wall_thickness_validation.max_abs_diff_mm || 0).toFixed(3) }} mm（未改写建模壁厚）</template>。
        </p>
        <el-tag v-if="entityMandrelInfo?.applied && activePreviewTab === 'mandrel'" type="success" size="small" style="margin-bottom:6px">
          <template v-if="entityMandrelInfo.route === 'native'">
            芯轴已生成（精确回转体）：{{ entityMandrelInfo.faces }} 面 / {{ entityMandrelInfo.solids }} 实体 / 体积 {{ fmtVolume(entityMandrelInfo.volume_after) }} mm³
          </template>
          <template v-else>
            芯轴已实体化（{{ entityMandrelInfo.route }}）：{{ entityMandrelInfo.faces }} 面 / {{ entityMandrelInfo.solids }} 实体 / 分型边 {{ entityMandrelInfo.parting_edges }} 条 / 体积 {{ fmtVolume(entityMandrelInfo.volume_after) }} mm³
          </template>
        </el-tag>
        <p v-if="cavityInfo && activePreviewTab === 'cavity'">
          型腔：有效全长 {{ cavityInfo.model_length_mm.toFixed(3) }} mm；首端直径 {{ cavityInfo.diameters_mm[0].toFixed(3) }} mm；末端直径 {{ cavityInfo.diameters_mm.at(-1).toFixed(3) }} mm<template v-if="cavityInfo.large_end_straight_mm > 0">；已剔除大端直管段 {{ cavityInfo.large_end_straight_mm.toFixed(3) }} mm</template>。
        </p>
        <el-tag v-if="entityCavityInfo?.applied && activePreviewTab === 'cavity'" type="success" size="small" style="margin-bottom:6px">
          <template v-if="entityCavityInfo.route === 'native'">
            型腔已生成（3 面光滑回转体）：{{ entityCavityInfo.faces }} 面 / {{ entityCavityInfo.solids }} 实体{{ entityCavityInfo.parting_edges > 0 ? ` / 分型边 ${entityCavityInfo.parting_edges} 条` : '' }} / 体积 {{ fmtVolume(entityCavityInfo.volume_after) }} mm³
          </template>
          <template v-else>
            型腔已实体化（{{ entityCavityInfo.route }}）：{{ entityCavityInfo.faces }} 面 / {{ entityCavityInfo.solids }} 实体 / 分型边 {{ entityCavityInfo.parting_edges }} 条 / 体积 {{ fmtVolume(entityCavityInfo.volume_after) }} mm³
          </template>
        </el-tag>
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="扩口芯轴" name="mandrel" :disabled="!hasMandrel">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'mandrel' && hasMandrel" :key="mandrelPreviewKey" :url="mandrelPreviewUrl" color="#e79b35" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="扩口型腔（全长）" name="cavity" :disabled="!hasCavityModel">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'cavity' && hasCavityModel" ref="cavityViewerRef" :key="cavityPreviewKey" :url="cavityPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane v-if="resultInfo.model_kind === 'mold'" label="外部反切模具" name="mold">
            <el-switch v-model="cutaway" active-text="剖开查看内部（仅影响预览）" />
            <StlViewer v-if="activePreviewTab === 'mold'" :key="previewKey" :url="previewUrl" :cutaway="cutaway" height="380" />
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else class="viewer-wrap">
        <StlViewer ref="viewerRef" :key="previewKey" :url="previewUrl" height="380" />
      </div>

      <div v-if="!configChanged" style="display:flex; gap:8px; flex-wrap:wrap; margin-top:12px">
        <el-button type="primary" @click="handleSave" :loading="saving">{{ saving ? '保存中...' : '保存' }}</el-button>
        <el-button type="warning" @click="handleDownload">{{ primaryDownloadText }}</el-button>
        <el-button
          v-if="hasMandrel && (resultInfo.model_kind === 'mold' || props.operation === 'shaping')"
          type="warning"
          @click="handleDownloadMandrel"
        >{{ props.operation === 'shaping' ? '下载成型芯轴STEP' : '下载扩口芯轴STEP' }}</el-button>
        <el-button v-if="hasCavityModel" type="info" @click="handleDownloadCavity">下载扩口腔体STEP</el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, ref, reactive, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useRfmStore } from '@/stores/rfm'
import { rfmApi } from '@/api/rfm'
import StlViewer from '@/components/StlViewer.vue'
import OuterEnvelopeViewer from '@/components/rfm/OuterEnvelopeViewer.vue'
import MoldOutputOptions from '@/components/rfm/MoldOutputOptions.vue'
import { saveBlob } from '@/utils/download'

const props = defineProps({
  operation: { type: String, required: true },
  showParams: { type: Boolean, default: true },
})

const emit = defineEmits(['generated'])

const rfmStore = useRfmStore()
const generating = ref(false)
const generatingStage = ref('正在生成模型，请稍候…')
const saving = ref(false)
const sessionReady = ref(false)
const hasCavityModel = ref(false)
const hasMandrel = ref(false)
const mandrelInfo = ref(null)
const cavityInfo = ref(null)
const mandrelPreviewUrl = ref('')
const mandrelPreviewKey = ref(0)
const resultInfo = ref({ vertices: 0, faces: 0 })
const analysisWarnings = ref('')
const analysisAlarms = ref([])
const flatteningDefaults = ref({ valid: true, warning: '', qa_warning: '' })
const flatteningDefaultsLoading = ref(false)
const flatteningDefaultsError = ref('')
const flatteningDefaultsSyncedForDesignId = ref(null)
let flatteningDefaultsTimer = null
let flatteningDefaultsSeq = 0
const previewKey = ref(0)
const outerPreviewKey = ref(0)
const cavityPreviewKey = ref(0)
const previewUrl = ref('')
const outerPreviewUrl = ref('')
const cavityPreviewUrl = ref('')
const activePreviewTab = ref('outer')
const rfmSessionId = ref('')
const viewerRef = ref(null)
const outerViewerRef = ref(null)
const cavityViewerRef = ref(null)
const config = reactive(
  props.operation === 'shaping'
    ? {
      mold_enabled: false,
      mold_auto_size: true,
      mold_margin: 15,
      parting_mode: 'ab',
      parting_topology: 'three',
      parting_angle: 45.0,
    }
    : { mold_enabled: false, mold_auto_size: true, mold_margin: 15 }
)
const showFlatteningPanel = computed(() => (
  props.operation === 'flattening'
  || (props.operation === 'bending' && Boolean(config.flattening_executed))
))
const generateBlocked = computed(() => (
  showFlatteningPanel.value
  && (flatteningDefaults.value?.valid === false || Boolean(flatteningDefaultsError.value))
))
const blockReason = computed(() => {
  if (!showFlatteningPanel.value) return ''
  if (flatteningDefaultsError.value) return flatteningDefaultsError.value
  if (flatteningDefaults.value?.valid === false) {
    return flatteningDefaults.value.warning || '最大截面几何校验未通过，禁止生成'
  }
  return ''
})
const v1Task = ref(null)
let v1Timer = null
const cutaway = ref(true)
const generatedConfig = ref('')
const routeOptions = computed(() => (props.operation === 'shaping'
  ? [
    { value: 'c1', label: 'c1 外推（c1 口径）' },
    { value: '121', label: '121 保形（v1 口径）' },
    { value: 'pipe', label: 'pipe 重蒙皮' },
  ]
  : [
    { value: 'pipe', label: 'pipe 重蒙皮（默认）' },
    { value: 'c1', label: 'c1 外推（4 面）' },
    { value: '121', label: '121 保形（当前口径）' },
  ]))
const routeHint = computed(() => {
  if (props.operation === 'shaping') {
    return 'c1 = c1 测量口径 + C1 外推；121 = v1 测量口径 + 121 保形。与流水线同一条路线；缺缓存时后台测量（显示进度，可取消）。'
  }
  if (props.operation === 'belling') {
    return '扩口芯轴直接生成精确回转体（3～4 面），此路线仅用于扩口型腔的 4 面实体化；pipe 为默认，121 用参考截面保形。'
  }
  return 'pipe 为默认；c1/121 都基于当前工序外形，121 用参考截面保形。'
})
const defaultEntityRoute = () => {
  if (props.operation === 'shaping') return 'outer_envelope'
  if (['belling', 'flattening', 'bending'].includes(props.operation)) return 'native'
  return 'pipe'
}
const entityRoute = ref(defaultEntityRoute())
const generatedRoute = ref(defaultEntityRoute())
const sourcePart = ref('')
const userPickedRoute = ref(false)
const entityInfo = ref(null)
const entityMandrelInfo = ref(null)
const entityCavityInfo = ref(null)
const shapingUploading = ref(false)
const shapingUploadId = ref('')
const shapingUploadName = ref('')
const shapingSessionId = ref('')
const envelopePreviewData = ref(null)
const mandrelPreviewData = ref(null)
const shapingMandrelError = ref('')
const shapingSourceError = ref('')
const shapingCacheStatus = ref(null)
let shapingCacheTimer = null
let shapingCachePolling = false
let shapingGenPollTimer = null
let shapingGenPolling = false
const canOperate = computed(() => rfmStore.hasSession || (props.operation === 'shaping' && Boolean(shapingUploadId.value)))
const designSourceName = computed(() => rfmStore.designRecord?.source_file_name || rfmStore.designRecord?.display_name || '')
const shapingCacheTag = computed(() => {
  if (props.operation !== 'shaping' || !shapingCacheStatus.value) return null
  const st = shapingCacheStatus.value
  if (st.status === 'ready') {
    const secs = st.elapsed_seconds ? ` · 上次耗时 ${Number(st.elapsed_seconds).toFixed(1)}s` : ''
    return { type: 'success', text: `成型缓存已就绪（点击生成可秒出${secs}）` }
  }
  if (st.status === 'running') {
    const pct = Math.max(0, Math.min(99, Number(st.progress) || 0))
    return { type: 'primary', text: `后台预生成中 ${pct}%${st.message ? ` · ${st.message}` : ''}` }
  }
  if (st.status === 'queued') {
    return { type: 'info', text: st.message || '已排队等待测量结束后自动预生成' }
  }
  if (st.status === 'none') {
    return { type: 'info', text: '尚未缓存（首次生成后自动持久化复用）' }
  }
  if (st.status === 'error') {
    return { type: 'warning', text: '后台预生成未完成，点击生成将直接重算' }
  }
  return null
})
const shapingMandrelDetail = computed(() => {
  const m = entityMandrelInfo.value
  if (!m) return ''
  const bits = []
  if (m.direction) bits.push(m.direction)
  if (m.fit_max_mm !== null && m.fit_max_mm !== undefined) {
    bits.push(`截面抽样最大偏差 ${Number(m.fit_max_mm).toFixed(4)} mm`)
  }
  if (m.fit_sample_count) bits.push(`核对测点 ${m.fit_sample_count}`)
  if (Array.isArray(m.cap_types) && m.cap_types.includes('ruled')) bits.push('沿非平面内缘封口')
  return bits.join('　')
})
const shapingMeasureRows = computed(() => {
  if (props.operation !== 'shaping' || !entityInfo.value) return []
  const pm = entityInfo.value.parting_measurements || {}
  const rows = []
  if (pm.surface_deviation_mm !== undefined) {
    rows.push({ label: '拟合外壁最大径向偏差', value: `${Number(pm.surface_deviation_mm).toFixed(4)} mm` })
  }
  if (Array.isArray(pm.end_outline_deviations_mm) && pm.end_outline_deviations_mm.length) {
    const maxRim = Math.max(...pm.end_outline_deviations_mm.map((v) => Number(v) || 0))
    rows.push({ label: '端面外轮廓最大偏差', value: `${maxRim.toFixed(5)} mm` })
  }
  if (pm.isocline_max_angle_deg !== undefined) {
    rows.push({ label: 'Y 向 0° 等斜度偏差', value: `${Number(pm.isocline_max_angle_deg).toExponential(2)}°` })
  }
  if (pm.seam_deviation_mm !== undefined) {
    rows.push({ label: '分型边最大偏差', value: `${Number(pm.seam_deviation_mm).toFixed(4)} mm` })
  }
  if (pm.cap_deviation_mm !== undefined) {
    rows.push({ label: '端盖平面偏差', value: `${Number(pm.cap_deviation_mm).toFixed(5)} mm` })
  }
  if (pm.parting_mirror_sample_max_mm !== undefined) {
    rows.push({ label: 'xOy 镜像对称误差', value: `${Number(pm.parting_mirror_sample_max_mm).toFixed(5)} mm` })
  }
  const cuts = entityInfo.value.trim_cuts || []
  if (cuts.length) {
    rows.push({
      label: '非平面管口切平',
      value: cuts.map((c) => `${c.axis}=${Number(c.plane_mm).toFixed(2)}mm (去${Number(c.max_removed_mm).toFixed(2)}mm)`).join('；'),
    })
  }
  return rows
})
const configChanged = computed(() => generatedConfig.value !== JSON.stringify(config)
  || generatedRoute.value !== entityRoute.value)

function fmtVolume(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 3 })
}

function signedFmt(value, digits = 2) {
  const num = Number(value)
  if (!Number.isFinite(num)) return '—'
  return `${num >= 0 ? '+' : ''}${num.toFixed(digits)}`
}

function monotonicAlertTitle(bendReport) {
  const isProfile = bendReport?.reference_mode === 'profile'
  const prefix = isProfile ? '基准型线非单向弯曲' : '中心线非单向弯曲'
  return bendReport?.monotonic?.truncated
    ? `${prefix}报警（已自动截断后段）`
    : `${prefix}提示（已按手动设置保留全长）`
}

function centerlineSourceLabel(source) {
  const map = {
    algorithm_c_sections: '算法 C 实测中心线（已清洗）',
    canonical_coarse: '导入预处理真中心线',
    step_extracted: '源 STEP 真中心线',
    step_extracted_cached: '源 STEP 真中心线（缓存）',
    section_centroid_fallback: '截面形心清洗回退',
    algorithm_a_profile: '算法 A 实测 xOy 型线',
    step_extracted_profile: '源 STEP 实时提取 xOy 型线',
    step_extracted_profile_cached: '源 STEP xOy 型线（缓存）',
    section_profile_points: '历史算法 A 站位型线点',
  }
  return map[source] || source || '截面形心'
}

function entityDetail(info) {
  if (!info) return ''
  const bits = []
  if (info.caliber) bits.push(`口径 ${info.caliber}`)
  if (info.source_part) bits.push(`源件 ${info.source_part}`)
  if (info.direction) bits.push(`类型 ${Array.isArray(info.direction) ? info.direction.map(v => Number(v).toFixed(2)).join(', ') : info.direction}`)
  if (info.sections_used) bits.push(`参与重建 ${info.sections_used}/${info.sections_total ?? '?'} 个截面`)
  if (info.fallback) bits.push(`回退原因：${info.fallback}`)
  if (info.problems && info.problems.length) bits.push(`提示：${info.problems.join('；')}`)
  if (info.seconds) bits.push(`耗时 ${Number(info.seconds).toFixed(1)} s`)
  return bits.join('　')
}

const primaryDownloadText = computed(() => {
  if (resultInfo.value.model_kind === 'mold') return '下载反切模具 STEP'
  if (props.operation === 'belling') return '下载扩口芯轴STEP'
  if (props.operation === 'shaping') return '下载外径形腔STEP'
  return '下载STEP'
})

watch(
  () => rfmStore.designRecord?.id,
  () => {
    if (!rfmStore.hasSession) return
    sessionReady.value = false
    userPickedRoute.value = false
    sourcePart.value = ''
    shapingUploadId.value = ''
    shapingUploadName.value = ''
    shapingSessionId.value = ''
    envelopePreviewData.value = null
    mandrelPreviewData.value = null
    shapingMandrelError.value = ''
    shapingSourceError.value = ''
    entityRoute.value = defaultEntityRoute()
    if (props.operation === 'shaping') refreshShapingCacheStatus({ schedule: true })
    generatedRoute.value = defaultEntityRoute()
    analysisWarnings.value = ''
    analysisAlarms.value = []
    flatteningDefaults.value = { valid: true, warning: '', qa_warning: '' }
    flatteningDefaultsError.value = ''
    flatteningDefaultsSyncedForDesignId.value = null
    if (flatteningDefaultsTimer) {
      clearTimeout(flatteningDefaultsTimer)
      flatteningDefaultsTimer = null
    }
    flatteningDefaultsSeq += 1
    for (const key of Object.keys(config)) delete config[key]
    Object.assign(config, { mold_enabled: false, mold_auto_size: true, mold_margin: 15 })
    if (props.operation === 'shaping') {
      config.parting_mode = 'ab'
      config.parting_topology = 'three'
      config.parting_angle = 45.0
    } else if (props.operation === 'belling') {
      config.exclude_large_end_straight = false
      const rowsData = Array.isArray(rfmStore.wallThicknessData) ? rfmStore.wallThicknessData : []
      const hasDataWall = rowsData.length > 0 && rowsData.every((r) => Number(r?.['壁厚(mm)']) > 0)
      config.wall_thickness_source = hasDataWall ? 'data' : 'constant'
      // 统一壁厚前端初值：图1大径端首站壁厚 -> T1 -> T3 -> 2.0（后端 init 后精确同步）
      let defaultWall = 0
      if (hasDataWall) {
        const firstP = Number(rowsData[0]?.['外径周长(mm)']) || 0
        const lastP = Number(rowsData[rowsData.length - 1]?.['外径周长(mm)']) || 0
        const bigRow = lastP > firstP ? rowsData[rowsData.length - 1] : rowsData[0]
        const w = Number(bigRow?.['壁厚(mm)'])
        if (Number.isFinite(w) && w > 0) defaultWall = Math.round(w * 1000) / 1000
      }
      if (!(defaultWall > 0) && rfmStore.T1 > 0) defaultWall = Math.round(rfmStore.T1 * 1000) / 1000
      if (!(defaultWall > 0) && rfmStore.T3 > 0) defaultWall = Math.round(rfmStore.T3 * 1000) / 1000
      config.wall_thickness = defaultWall > 0 ? defaultWall : 2.0
    } else if (props.operation === 'flattening') {
      const maxLen = rfmStore.centerlineLength > 0 ? rfmStore.centerlineLength : 200
      config.exclude_large_end_straight = false
      config.flattening_length = Math.min(rfmStore.L1 > 0 ? rfmStore.L1 : 200, maxLen)
      config.flattening_allowance = 0
      config.total_length = rfmStore.centerlineLength > 0 ? rfmStore.centerlineLength : undefined
      config.num_sections = 200
      config.flattening_ratio = 1.0
      config.press_axis = 'y'
      config.perimeter_offset_mm = 2.0
      config.canonical_align = true
    } else if (props.operation === 'bending') {
      const maxLen = rfmStore.centerlineLength > 0 ? rfmStore.centerlineLength : 200
      config.bending_reference_mode = 'centerline'
      config.bending_profile_side = 'auto'
      config.exclude_large_end_straight = false
      config.trim_non_monotonic_bend = false
      config.smooth_large_end_isocline = true
      config.bend_percent = 100
      config.num_sections = 152
      config.flattening_executed = false
      config.flattening_length = Math.min(rfmStore.L1 > 0 ? rfmStore.L1 : 200, maxLen)
      config.flattening_allowance = 0
      config.flattening_ratio = 1.0
      config.press_axis = 'y'
      config.perimeter_offset_mm = 2.0
      config.canonical_align = true
      const previous = rfmStore.processConfigs.flattening
      if (previous) {
        for (const key of ['flattening_length', 'flattening_allowance', 'flattening_ratio', 'press_axis', 'perimeter_offset_mm', 'total_length', 'num_sections', 'exclude_large_end_straight']) {
          if (previous[key] !== undefined) config[key] = previous[key]
        }
      }
    }
    Object.assign(config, rfmStore.processConfigs[props.operation] || {})
    if (props.operation === 'bending') {
      // 每次进入或切换设计都从关闭开始；已保存配置只恢复其他压弯/压扁参数。
      config.flattening_executed = false
      if (!config.bending_reference_mode) config.bending_reference_mode = 'centerline'
      if (!config.bending_profile_side) config.bending_profile_side = 'auto'
      if (config.smooth_large_end_isocline === undefined || config.smooth_large_end_isocline === null) {
        config.smooth_large_end_isocline = true
      }
      if (config.trim_non_monotonic_bend === undefined || config.trim_non_monotonic_bend === null) {
        config.trim_non_monotonic_bend = config.smooth_large_end_isocline ? false : (config.bending_reference_mode !== 'profile')
      }
    }
    if (props.operation === 'flattening' || props.operation === 'bending') {
      if (config.exclude_large_end_straight === undefined || config.exclude_large_end_straight === null) {
        config.exclude_large_end_straight = false
      }
      if (config.perimeter_offset_mm === undefined || config.perimeter_offset_mm === null) config.perimeter_offset_mm = 2.0
      if (config.flattening_allowance === undefined || config.flattening_allowance === null) config.flattening_allowance = 0
    }
  },
  { immediate: true }
)

watch(
  [
    () => config.perimeter_offset_mm,
    () => config.flattening_length,
    () => config.flattening_executed,
    () => config.exclude_large_end_straight,
    () => rfmStore.designRecord?.id,
  ],
  () => scheduleFlatteningDefaults(),
  { immediate: true }
)

onActivated(() => {
  // 压弯页被 keep-alive 缓存后再次进入，也必须重新从“先执行压扁工序”关闭开始。
  if (props.operation === 'bending') {
    config.flattening_executed = false
  }
  if (props.operation === 'shaping') {
    refreshShapingCacheStatus({ schedule: true })
  }
})

function stopShapingCachePolling() {
  shapingCachePolling = false
  if (shapingCacheTimer) {
    clearTimeout(shapingCacheTimer)
    shapingCacheTimer = null
  }
}

function stopShapingGenPolling() {
  shapingGenPolling = false
  if (shapingGenPollTimer) {
    clearTimeout(shapingGenPollTimer)
    shapingGenPollTimer = null
  }
}

function currentShapingCacheParams() {
  if (shapingUploadId.value) return { upload_id: shapingUploadId.value }
  if (rfmStore.designRecord?.id) return { design_id: rfmStore.designRecord.id }
  if (shapingSessionId.value) return { session_id: shapingSessionId.value }
  return null
}

async function refreshShapingCacheStatus({ schedule = true } = {}) {
  if (props.operation !== 'shaping') return
  const params = currentShapingCacheParams()
  if (!params) {
    shapingCacheStatus.value = null
    stopShapingCachePolling()
    return
  }
  stopShapingCachePolling()
  shapingCachePolling = schedule
  let keepPolling = false
  try {
    const res = await rfmApi.shapingCacheStatus(params)
    const data = res.data || {}
    shapingCacheStatus.value = data
    keepPolling = Boolean(schedule && shapingCachePolling && (data.status === 'running' || data.status === 'queued'))
  } catch {
    keepPolling = false
  } finally {
    if (keepPolling && shapingCachePolling) {
      shapingCacheTimer = setTimeout(() => {
        refreshShapingCacheStatus({ schedule: true })
      }, 2000)
    } else {
      stopShapingCachePolling()
    }
  }
}

function startShapingGenPolling(pollParams) {
  stopShapingGenPolling()
  if (!pollParams) return
  shapingGenPolling = true
  const tick = async () => {
    if (!shapingGenPolling || !generating.value) return
    try {
      const stRes = await rfmApi.shapingCacheStatus(pollParams)
      const st = stRes.data || {}
      shapingCacheStatus.value = st
      if (st.status === 'running' && st.message) {
        generatingStage.value = `正在等待后台预生成完成（${Math.round(Number(st.progress) || 0)}%）· ${st.message}`
      }
      if (st.status === 'ready' || st.status === 'error') {
        stopShapingGenPolling()
        return
      }
    } catch {
      /* ignore transient poll errors */
    }
    if (shapingGenPolling && generating.value) {
      shapingGenPollTimer = setTimeout(tick, 1800)
    }
  }
  shapingGenPollTimer = setTimeout(tick, 1800)
}

function stopV1Polling() {
  if (v1Timer) {
    clearInterval(v1Timer)
    v1Timer = null
  }
}

function pollCaliber(taskId, route) {
  const isV1 = route === '121'
  return new Promise((resolve, reject) => {
    const started = Date.now()
    stopV1Polling()
    v1Timer = setInterval(async () => {
      try {
        const res = isV1 ? await rfmApi.v1Status(taskId) : await rfmApi.c1Status(taskId)
        const task = res.data || {}
        v1Task.value = { ...v1Task.value, ...task }
        if (task.status === 'done') {
          stopV1Polling()
          resolve(task)
        } else if (task.status === 'error') {
          stopV1Polling()
          reject(new Error(task.message || task.error || '测量失败'))
        } else if (task.status === 'cancelled') {
          stopV1Polling()
          reject(new Error('已取消测量'))
        } else if (Date.now() - started > 2 * 3600 * 1000) {
          stopV1Polling()
          reject(new Error('测量超时'))
        }
      } catch (e) {
        stopV1Polling()
        reject(e)
      }
    }, 2000)
  })
}

async function ensureCaliber(sid, route, force = false) {
  if (props.operation !== 'shaping' || (route !== '121' && route !== 'c1')) return
  const isV1 = route === '121'
  const label = isV1 ? 'v1' : 'c1'
  stopV1Polling()
  v1Task.value = null
  generatingStage.value = `正在检查 ${label} 测量缓存…`
  const res = isV1 ? await rfmApi.prepareV1(sid, force) : await rfmApi.prepareC1(sid, force)
  const task = res.data || {}
  v1Task.value = task
  if (task.status === 'cached') {
    ElMessage.info(`已复用该件的 ${label} 测量缓存`)
    return
  }
  if (task.status !== 'running' && task.status !== 'cancelling') {
    throw new Error(task.message || `${label} 测量启动失败`)
  }
  // 测量期间放开 loading 遮罩，进度条和「取消」才点得到。
  generating.value = false
  generatingStage.value = `正在测量 ${label} 口径…`
  try {
    await pollCaliber(task.task_id, route)
    ElMessage.success(`${label} 口径已就绪，继续生成实体`)
  } finally {
    generating.value = true
  }
}

async function cancelV1() {
  const task = v1Task.value
  if (!task?.task_id) return
  const isV1 = (task.end_treatment || 'v1') === 'v1'
  try {
    if (isV1) await rfmApi.v1Cancel(task.task_id)
    else await rfmApi.c1Cancel(task.task_id)
    v1Task.value = { ...task, status: 'cancelling', message: '正在取消测量…' }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '取消失败')
  }
}

async function remeasureCaliber() {
  const sid = rfmSessionId.value
  if (!sid) {
    ElMessage.warning('请先生成一次模型，再重新测量口径')
    return
  }
  const route = entityRoute.value
  if (route !== '121' && route !== 'c1') {
    ElMessage.warning('请先把实体化路线切到 c1 或 121')
    return
  }
  const label = route === '121' ? 'v1' : 'c1'
  try {
    generating.value = false
    await ensureCaliber(sid, route, true)
    ElMessage.success(`${label} 口径已更新，请点击「生成模型」`)
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || `${label} 测量失败`)
  } finally {
    generating.value = false
    generatingStage.value = '正在生成模型，请稍候…'
  }
}

function onRouteChange() {
  userPickedRoute.value = true
  v1Task.value = null
  stopV1Polling()
}

async function refreshFlatteningDefaults() {
  if (!showFlatteningPanel.value) return
  const designId = rfmStore.designRecord?.id
  if (designId === undefined || designId === null || designId === '') return
  const seq = ++flatteningDefaultsSeq
  flatteningDefaultsLoading.value = true
  try {
    const isFirstSync = flatteningDefaultsSyncedForDesignId.value !== designId
    const hasSavedConfig = Boolean(rfmStore.processConfigs[props.operation])
    const res = await rfmApi.flatteningDefaults(
      designId,
      config.perimeter_offset_mm ?? 2.0,
      '',
      Boolean(config.exclude_large_end_straight),
      isFirstSync && !hasSavedConfig ? null : (config.flattening_length ?? null),
    )
    if (seq !== flatteningDefaultsSeq) return
    const data = res.data || {}
    if (!data.success) throw new Error(data.message || '压扁参数预计算失败')
    const previous = flatteningDefaults.value || {}
    const oldDefaultK = Number(previous.default_k)
    const oldEffectiveLen = Number(previous.effective_length_mm)
    const currentK = Number(config.flattening_ratio)
    const floor2 = (v) => Math.floor(Number(v) * 100 + 1e-9) / 100
    const effLen = Number(data.effective_length_mm)
    if (Number.isFinite(effLen) && effLen > 0) {
      const recTotal = Number.isFinite(Number(data.recommended_total_length_mm))
        ? Number(data.recommended_total_length_mm)
        : floor2(effLen)
      const recFl = Number.isFinite(Number(data.recommended_flattening_length_mm))
        ? Number(data.recommended_flattening_length_mm)
        : floor2(Math.min(Number(rfmStore.L1) > 0 ? Number(rfmStore.L1) : 200, recTotal))
      const prevSrc = Number(data.source_length_mm)

      if (props.operation === 'flattening') {
        if (isFirstSync && !hasSavedConfig) {
          config.total_length = recTotal
          config.flattening_length = recFl
        } else {
          const curTotal = Number(config.total_length)
          const shouldSyncTotal = !Number.isFinite(curTotal)
            || curTotal <= 0
            || (Number.isFinite(oldEffectiveLen) && Math.abs(curTotal - oldEffectiveLen) <= 0.25)
            || (Number.isFinite(prevSrc) && Math.abs(curTotal - prevSrc) <= 0.25)
            || curTotal > recTotal
          if (shouldSyncTotal) {
            config.total_length = recTotal
          }
          const capLen = Number(config.total_length) > 0
            ? Math.min(Number(config.total_length), recTotal)
            : recTotal
          if (Number(config.flattening_length) > capLen) {
            config.flattening_length = capLen
          }
        }
      } else if (props.operation === 'bending' && config.flattening_executed) {
        if (isFirstSync && !hasSavedConfig && !rfmStore.processConfigs.flattening) {
          config.flattening_length = recFl
        } else if (Number(config.flattening_length) > recTotal) {
          config.flattening_length = recTotal
        }
      }
      flatteningDefaultsSyncedForDesignId.value = designId
    }
    if (data.valid && Number.isFinite(Number(data.default_k))) {
      const kMin = Number(data.k_min)
      const kMax = Number(data.k_max)
      const followsDefault = !Number.isFinite(oldDefaultK)
        || !Number.isFinite(currentK)
        || Math.abs(currentK - oldDefaultK) <= 1e-6
        || currentK < kMin - 1e-4
        || currentK > kMax + 1e-4
      if (followsDefault) config.flattening_ratio = Number(data.default_k)
    }
    if (data.press_axis && data.press_axis !== config.press_axis) {
      config.press_axis = data.press_axis
    }
    flatteningDefaults.value = data
    flatteningDefaultsError.value = ''
  } catch (e) {
    if (seq !== flatteningDefaultsSeq) return
    const message = e?.response?.data?.message || e?.message || '压扁参数预计算失败'
    flatteningDefaultsError.value = message
    flatteningDefaults.value = {
      ...(flatteningDefaults.value || {}),
      valid: false,
      warning: message,
    }
  } finally {
    if (seq === flatteningDefaultsSeq) flatteningDefaultsLoading.value = false
  }
}

function scheduleFlatteningDefaults(immediate = false) {
  if (!showFlatteningPanel.value) return
  if (flatteningDefaultsTimer) clearTimeout(flatteningDefaultsTimer)
  flatteningDefaultsTimer = null
  if (immediate) {
    refreshFlatteningDefaults()
    return
  }
  flatteningDefaultsTimer = setTimeout(() => {
    flatteningDefaultsTimer = null
    refreshFlatteningDefaults()
  }, 300)
}

onBeforeUnmount(() => {
  stopV1Polling()
  stopShapingCachePolling()
  stopShapingGenPolling()
  if (flatteningDefaultsTimer) clearTimeout(flatteningDefaultsTimer)
})

async function onShapingStepPick(uploadFile) {
  const raw = uploadFile?.raw
  if (!raw) return
  shapingUploading.value = true
  try {
    const res = await rfmApi.uploadShapingStep(raw, '')
    if (!res.data?.success) throw new Error(res.data?.message || '上传失败')
    shapingUploadId.value = res.data.upload_id
    shapingUploadName.value = res.data.source_step_name || raw.name
    shapingSessionId.value = res.data.session_id
    shapingCacheStatus.value = res.data.cache_status || null
    if (!config.parting_mode) {
      config.parting_mode = 'ab'
      config.parting_topology = 'three'
      config.parting_angle = 45.0
    }
    sessionReady.value = false
    envelopePreviewData.value = null
    mandrelPreviewData.value = null
    shapingMandrelError.value = ''
    shapingSourceError.value = ''
    refreshShapingCacheStatus({ schedule: true })
    ElMessage.success(`已就绪源 STEP：${shapingUploadName.value}`)
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || 'STEP 上传校验失败')
  } finally {
    shapingUploading.value = false
  }
}

async function handleGenerate(forceRefresh = false) {
  const force = forceRefresh === true
  if (!canOperate.value) {
    ElMessage.warning(props.operation === 'shaping' ? '请先加载数据或在本页上传原始 STEP 文件' : '请先加载数据')
    return
  }
  generating.value = true
  generatingStage.value = '正在初始化会话…'
  sessionReady.value = false
  hasCavityModel.value = false
  hasMandrel.value = false
  mandrelInfo.value = null
  cavityInfo.value = null
  entityInfo.value = null
  entityMandrelInfo.value = null
  entityCavityInfo.value = null
  envelopePreviewData.value = null
  mandrelPreviewData.value = null
  shapingMandrelError.value = ''
  shapingSourceError.value = ''
  try {
    let sid = ''
    let baseConfig = {}
    if (rfmStore.hasSession) {
      const designId = rfmStore.designRecord?.id
      const initRes = await rfmApi.initFromDesign(designId, props.operation)
      if (!initRes.data.success) {
        ElMessage.error(initRes.data.message || '初始化失败')
        return
      }
      sid = initRes.data.session_id
      baseConfig = initRes.data.config || {}
      sourcePart.value = initRes.data.source_part || ''
      if (props.operation === 'belling' && initRes.data.default_working_wall_thickness > 0) {
        const savedBell = rfmStore.processConfigs.belling
        if (!savedBell || savedBell.wall_thickness === undefined) {
          config.wall_thickness = Number(initRes.data.default_working_wall_thickness)
        }
      }
      if (!userPickedRoute.value && initRes.data.default_entity_route) {
        entityRoute.value = initRes.data.default_entity_route
      }
      analysisAlarms.value = Array.isArray(initRes.data.analysis_quality?.alarms)
        ? initRes.data.analysis_quality.alarms.filter((item) => item && typeof item === 'object')
        : []
      const alarmTexts = new Set(
        analysisAlarms.value.map((alarm) => `【${alarm.title || '测量报警'}】${alarm.reason || ''}`),
      )
      analysisWarnings.value = (initRes.data.analysis_quality?.warnings || [])
        .filter((text) => !alarmTexts.has(text))
        .join('；')
      if (props.operation === 'shaping' && initRes.data.source_step_error && !shapingUploadId.value) {
        shapingSourceError.value = initRes.data.source_step_error
        ElMessage.error(initRes.data.source_step_error)
        return
      }
    } else {
      sid = shapingSessionId.value
      sourcePart.value = shapingUploadName.value
    }

    generatingStage.value = '正在应用操作参数…'
    const effectiveConfig = { ...baseConfig, ...config }
    if (props.operation === 'belling') {
      // 剔除旧会话缓存中可能残留的长度截断/延长字段，确保后端走全长等长口径
      delete effectiveConfig.belling_length
      delete effectiveConfig.match_cavity_length
      delete effectiveConfig.length_allowance
    }
    if (!effectiveConfig.total_length && baseConfig.total_length) {
      effectiveConfig.total_length = baseConfig.total_length
    }
    if (showFlatteningPanel.value) {
      await refreshFlatteningDefaults()
      if (generateBlocked.value) {
        ElMessage.error(blockReason.value || '最大截面几何校验未通过，禁止生成')
        return
      }
      effectiveConfig.perimeter_offset_mm = config.perimeter_offset_mm
      effectiveConfig.flattening_ratio = config.flattening_ratio
      effectiveConfig.press_axis = config.press_axis
      effectiveConfig.exclude_large_end_straight = config.exclude_large_end_straight
      effectiveConfig.flattening_length = config.flattening_length
      // 清理旧会话缓存中可能残留的 transition_length，确保统一走两段式黑箱
      delete effectiveConfig.transition_length
      if (props.operation === 'flattening') {
        effectiveConfig.total_length = config.total_length
      }
    }
    const processRes = await rfmApi.process(sid, effectiveConfig)
    if (!processRes.data.success) throw new Error(processRes.data.message || '参数保存失败')

    if (props.operation !== 'shaping') {
      await ensureCaliber(sid, entityRoute.value)
    }
    generatingStage.value = props.operation === 'shaping'
      ? (shapingCacheStatus.value?.status === 'ready' && !force
        ? '命中持久化缓存，正在秒级加载外径型腔与成型芯轴…'
        : '正在提取外壁分型实体并生成 3 面整面芯轴…')
      : '正在生成模型并实体化（复杂管件可能需要数分钟，请勿关闭页面）…'
    const genPayload = { entity_route: entityRoute.value }
    if (props.operation === 'shaping') {
      stopShapingCachePolling()
      if (shapingUploadId.value) genPayload.shaping_upload_id = shapingUploadId.value
      if (force) genPayload.force = true
      const alreadyReady = shapingCacheStatus.value?.status === 'ready'
      if (!force && !alreadyReady) {
        startShapingGenPolling(currentShapingCacheParams())
      }
    }
    const genRes = await rfmApi.generate(sid, genPayload)
    stopShapingGenPolling()
    if (!genRes.data.success) {
      ElMessage.error(genRes.data.message || '生成失败')
      return
    }
    entityInfo.value = genRes.data.entity || null
    envelopePreviewData.value = genRes.data.envelope_preview || null

    resultInfo.value = {
      vertices: genRes.data.vertices,
      faces: genRes.data.faces,
      model_kind: genRes.data.model_kind,
      mold_info: genRes.data.mold_info,
      section_summary: genRes.data.section_summary,
      quality: genRes.data.quality,
      bend_report: genRes.data.bend_report || null,
    }
    rfmSessionId.value = sid
    // Surface-check findings share the existing warning strip. A rejected part
    // never reaches this point: the API answers 400 and the message is toasted.
    const qualityWarnings = genRes.data.quality?.warnings || []
    if (qualityWarnings.length) {
      analysisWarnings.value = [analysisWarnings.value, ...qualityWarnings].filter(Boolean).join('；')
    }

    if (genRes.data.model_kind === 'mold') {
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      const sizes = genRes.data.mold_info.size_xyz_mm
      for (const [i, axis] of ['x', 'y', 'z'].entries()) config['mold_size_' + axis] = sizes[i]
    }
    if (props.operation === 'belling') {
      generatingStage.value = '正在生成扩口芯轴…'
      const mandrelRes = genRes.data.model_kind === 'mandrel' ? genRes : await rfmApi.generateMandrel(sid, { entity_route: entityRoute.value })
      if (!mandrelRes.data.success) throw new Error(mandrelRes.data.message || '芯轴生成失败')
      hasMandrel.value = true
      mandrelInfo.value = mandrelRes.data.belling_profile
      entityMandrelInfo.value = mandrelRes.data.entity || null
      entityInfo.value = mandrelRes.data.entity || entityInfo.value
      mandrelPreviewUrl.value = rfmApi.previewMandrelUrl(sid, Date.now())
      mandrelPreviewKey.value++
      activePreviewTab.value = 'mandrel'
      generatingStage.value = '芯轴已生成，正在生成扩口型腔…'
      const cavityRes = await rfmApi.generateCavity(sid, { entity_route: entityRoute.value })
      if (!cavityRes.data.success) throw new Error(cavityRes.data.message || '扩口型腔生成失败')
      hasCavityModel.value = true
      cavityInfo.value = cavityRes.data.belling_profile
      entityCavityInfo.value = cavityRes.data.entity || null
      cavityPreviewUrl.value = rfmApi.previewCavityUrl(sid, Date.now())
      cavityPreviewKey.value++
    } else if (genRes.data.model_kind === 'mold') {
      // Primary mold preview was set above.
    } else if (props.operation === 'shaping') {
      hasMandrel.value = Boolean(genRes.data.has_mandrel)
      entityMandrelInfo.value = genRes.data.mandrel_entity || null
      mandrelPreviewData.value = genRes.data.mandrel_preview || null
      shapingMandrelError.value = genRes.data.mandrel_error || ''
      const outerCacheKey = Date.now()
      outerPreviewUrl.value = rfmApi.previewUrl(sid, outerCacheKey)
      outerPreviewKey.value++
      if (hasMandrel.value) {
        mandrelPreviewUrl.value = rfmApi.previewMandrelUrl(sid, outerCacheKey)
        mandrelPreviewKey.value++
      }
      activePreviewTab.value = 'outer'
      sessionReady.value = true
      rfmSessionId.value = sid
    } else {
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      rfmSessionId.value = sid
    }

    if (props.operation === 'shaping' && genRes.data.model_kind === 'mold') {
      hasMandrel.value = Boolean(genRes.data.has_mandrel)
      entityMandrelInfo.value = genRes.data.mandrel_entity || null
      mandrelPreviewData.value = genRes.data.mandrel_preview || null
      shapingMandrelError.value = genRes.data.mandrel_error || ''
      if (hasMandrel.value) {
        mandrelPreviewUrl.value = rfmApi.previewMandrelUrl(sid, Date.now())
        mandrelPreviewKey.value++
      }
      activePreviewTab.value = 'mold'
    }

    sessionReady.value = true
    if (rfmStore.hasSession) {
      rfmStore.rememberProcessConfig(props.operation, effectiveConfig)
    }
    generatedConfig.value = JSON.stringify(config)
    generatedRoute.value = entityRoute.value
    emit('generated')
    if (props.operation === 'shaping') {
      refreshShapingCacheStatus({ schedule: false })
    }
    ElMessage.success(
      props.operation === 'belling'
        ? '扩口芯轴与型腔已生成'
        : props.operation === 'shaping'
          ? (hasMandrel.value
            ? (genRes.data.cache_hit
              ? (genRes.data.model_kind === 'mold' ? '已复用缓存并生成反切模具与成型芯轴' : '已复用预生成缓存，外径型腔与成型芯轴已就绪')
              : (genRes.data.model_kind === 'mold' ? '反切模具与成型芯轴已生成' : `外径型腔与成型芯轴已生成（${Number(genRes.data.elapsed_seconds || 0).toFixed(1)}s）`))
            : '外径型腔已生成（芯轴未生成，请查看芯轴页提示）')
          : genRes.data.model_kind === 'mold'
            ? '反切模具生成成功'
            : '模型生成成功',
    )
  } catch (e) {
    stopShapingGenPolling()
    const msg = e.response?.data?.message || e.message || '生成失败'
    if (props.operation === 'shaping' && msg.includes('STEP')) {
      shapingSourceError.value = msg
    }
    ElMessage.error(msg)
  } finally {
    stopShapingGenPolling()
    generating.value = false
    generatingStage.value = '正在生成模型，请稍候…'
  }
}

async function regenerate() {
  sessionReady.value = false
  hasCavityModel.value = false
  await handleGenerate(props.operation === 'shaping')
}

async function handleSave() {
  if (!rfmSessionId.value) return
  saving.value = true
  try {
    const res = await rfmApi.save(rfmSessionId.value)
    if (res.data.success) ElMessage.success('保存成功')
    else ElMessage.error(res.data.message)
  } catch { ElMessage.error('保存失败') }
  finally { saving.value = false }
}

/** 服务端 Content-Disposition 里的文件名（RFC 5987 优先） */
function serverFileName(res, fallback) {
  const cd = (res && res.headers && (res.headers['content-disposition'] || res.headers['Content-Disposition'])) || ''
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd)
  if (star) { try { return decodeURIComponent(star[1]) } catch { return star[1] } }
  const plain = /filename="?([^";]+)"?/i.exec(cd)
  if (plain) { try { return decodeURIComponent(plain[1]) } catch { return plain[1] } }
  return fallback
}

function preferredName(info, fallback) {
  const named = info && info.download_name
  return named || fallback
}

async function handleDownload() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.download(rfmSessionId.value)
    const fallback = resultInfo.value.model_kind === 'mold'
      ? '反切模具.step'
      : props.operation === 'belling'
        ? '扩口芯轴.step'
        : props.operation === 'shaping'
          ? '外径形腔.step'
          : 'rfm_model.step'
    saveBlob(res.data, serverFileName(res, preferredName(entityInfo.value, fallback)))
    ElMessage.success('下载成功')
  } catch {
    ElMessage.error('下载失败，请确认已登录')
  }
}

async function handleDownloadMandrel() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.downloadMandrel(rfmSessionId.value)
    const fallback = props.operation === 'shaping' ? '成型芯轴.step' : '扩口芯轴.step'
    saveBlob(res.data, serverFileName(res, preferredName(entityMandrelInfo.value, fallback)))
    ElMessage.success('下载成功')
  } catch { ElMessage.error('芯轴下载失败，请重新生成') }
}

async function handleDownloadCavity() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.downloadCavity(rfmSessionId.value)
    saveBlob(res.data, serverFileName(res, preferredName(entityCavityInfo.value, '扩口腔体.step')))
    ElMessage.success('下载成功')
  } catch {
    ElMessage.error('下载失败，请确认已登录')
  }
}
</script>

<style scoped>
.rfm-shell { display: flex; flex-direction: column; gap: 16px; }
.entity-route-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; }
.entity-route-label { font-size: 13px; color: #606266; }
.entity-route-hint { font-size: 12px; color: #909399; }
.v1-status { display: flex; align-items: center; gap: 10px; margin: 0 0 12px; }
.v1-status-text { font-size: 12px; color: #606266; max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.section-card { max-width: 1000px; }
.viewer-wrap { margin-bottom: 12px; }
.rfm-alarm-line { font-size: 12px; line-height: 1.65; color: #7a1a12; margin-top: 3px; word-break: break-word; }
</style>
