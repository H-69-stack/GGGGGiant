<template>
  <div ref="containerRef" class="stl-viewer" :style="{ height: height + 'px' }"></div>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js'
import { mergeVertices } from 'three/examples/jsm/utils/BufferGeometryUtils.js'

const props = defineProps({
  url: { type: String, default: '' },
  data: { type: [ArrayBuffer, null], default: null },
  height: { type: [Number, String], default: 400 },
  color: { type: String, default: '#1890ff' }
})

const containerRef = ref(null)
let scene, camera, renderer, controls, mesh, axesGroup
let pendingGeometry = null

onMounted(() => {
  console.log('[StlViewer] onMounted, url:', props.url)
  initScene()
  if (props.url) loadFromUrl(props.url)
  else if (props.data) loadFromData(props.data)
})

onBeforeUnmount(() => {
  pendingGeometry = null
  if (renderer) {
    renderer.dispose()
    renderer.forceContextLoss()
  }
  if (controls) controls.dispose()
})

watch(() => props.url, (val) => {
  console.log('[StlViewer] url changed to:', val)
  if (val) loadFromUrl(val)
})
watch(() => props.data, (val) => {
  if (val) loadFromData(val)
})

function initScene() {
  if (renderer) {
    return
  }
  const container = containerRef.value
  if (!container) { console.error('[StlViewer] container not found'); return }
  const width = container.clientWidth
  const height = container.clientHeight
  console.log('[StlViewer] container size:', width, 'x', height)
  if (width === 0 || height === 0) {
    console.warn('[StlViewer] container has zero dimensions, waiting...')
    setTimeout(() => initScene(), 200)
    return
  }

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0xf0f2f5)

  camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 10000)
  camera.position.set(100, 100, 100)

  renderer = new THREE.WebGLRenderer({ antialias: true })
  renderer.setSize(width, height)
  renderer.setPixelRatio(window.devicePixelRatio)
  container.appendChild(renderer.domElement)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true

  // Lights
  const ambient = new THREE.AmbientLight(0xffffff, 0.5)
  scene.add(ambient)
  const directional = new THREE.DirectionalLight(0xffffff, 0.8)
  directional.position.set(100, 200, 150)
  scene.add(directional)

  // Grid
  const grid = new THREE.GridHelper(2000, 20, 0xcccccc, 0xe0e0e0)
  scene.add(grid)

  animate()
  if (pendingGeometry) {
    const geometry = pendingGeometry
    pendingGeometry = null
    addGeometry(geometry)
  }
  console.log('[StlViewer] Scene initialized, renderer attached')
}

function createAxisLabel(text, color, labelSize) {
  const canvas = document.createElement('canvas')
  canvas.width = 512
  canvas.height = 256
  const ctx = canvas.getContext('2d')
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  ctx.font = 'bold 190px Arial'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillStyle = color
  ctx.lineWidth = 12
  ctx.strokeStyle = '#ffffff'
  ctx.strokeText(text, canvas.width / 2, canvas.height / 2)
  ctx.fillText(text, canvas.width / 2, canvas.height / 2)

  const texture = new THREE.CanvasTexture(canvas)
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true })
  const sprite = new THREE.Sprite(material)
  sprite.scale.set(labelSize, labelSize * 0.5, 1)
  return sprite
}

function addAxisArrow(axis, color, length, radius, headLength) {
  const dirMap = {
    x: new THREE.Vector3(1, 0, 0),
    y: new THREE.Vector3(0, 1, 0),
    z: new THREE.Vector3(0, 0, 1),
  }
  const arrow = new THREE.ArrowHelper(
    dirMap[axis],
    new THREE.Vector3(0, 0, 0),
    length,
    color,
    headLength,
    radius * 5
  )
  arrow.line.material.linewidth = 8
  axesGroup.add(arrow)
}

function updateAxes(size) {
  if (!scene) return
  if (axesGroup) {
    scene.remove(axesGroup)
  }

  const axisLength = Math.max(size * 1.1, 130)
  const axisRadius = Math.max(axisLength * 0.012, 4)
  const headLength = axisLength * 0.16
  const labelSize = Math.max(size * 0.9, 90)
  axesGroup = new THREE.Group()
  addAxisArrow('x', 0xff3333, axisLength, axisRadius, headLength)
  addAxisArrow('y', 0x22aa22, axisLength, axisRadius, headLength)
  addAxisArrow('z', 0x2266ff, axisLength, axisRadius, headLength)

  const xLabel = createAxisLabel('X', '#ff3333', labelSize)
  xLabel.position.set(axisLength * 1.18, 0, 0)
  axesGroup.add(xLabel)

  const yLabel = createAxisLabel('Y', '#22aa22', labelSize)
  yLabel.position.set(0, axisLength * 1.18, 0)
  axesGroup.add(yLabel)

  const zLabel = createAxisLabel('Z', '#2266ff', labelSize)
  zLabel.position.set(0, 0, axisLength * 1.18)
  axesGroup.add(zLabel)

  scene.add(axesGroup)
}

function animate() {
  requestAnimationFrame(animate)
  controls.update()
  renderer.render(scene, camera)
}

function loadFromUrl(url) {
  if (!url) {
    console.warn('[StlViewer] loadFromUrl called with empty url')
    return
  }
  console.log('[StlViewer] loadFromUrl:', url)
  const headers = {}
  const token = localStorage.getItem('authToken')
  if (token) headers['X-Auth-Token'] = token

  fetch(url, { credentials: 'include', headers })
    .then(r => {
      console.log('[StlViewer] fetch status:', r.status, 'size:', r.headers.get('content-length'))
      if (!r.ok) throw new Error(`HTTP ${r.status}: ${r.statusText}`)
      return r.arrayBuffer()
    })
    .then(buffer => {
      console.log('[StlViewer] fetched buffer size:', buffer.byteLength)
      if (buffer.byteLength === 0) {
        console.error('[StlViewer] Empty buffer received')
        return
      }
      const loader = new STLLoader()
      const geometry = prepareGeometry(loader.parse(buffer))
      if (!geometry || !geometry.attributes.position || geometry.attributes.position.count === 0) {
        console.error('[StlViewer] Geometry has no vertices')
        return
      }
      console.log('[StlViewer] parsed geometry, vertices:', geometry.attributes.position.count)
      if (!scene || !camera || !controls) {
        pendingGeometry = geometry
        initScene()
        return
      }
      addGeometry(geometry)
    })
    .catch(err => {
      console.error('[StlViewer] Load error:', err)
    })
}

function loadFromData(data) {
  if (!data || data.byteLength === 0) {
    console.warn('[StlViewer] Empty data, skipping')
    return
  }
  try {
    const loader = new STLLoader()
    const geometry = prepareGeometry(loader.parse(data))
    if (!geometry || !geometry.attributes.position || geometry.attributes.position.count === 0) {
      console.warn('[StlViewer] Geometry has no vertices, skipping')
      return
    }
    if (!scene || !camera || !controls) {
      pendingGeometry = geometry
      initScene()
      return
    }
    addGeometry(geometry)
  } catch (e) {
    console.error('[StlViewer] Parse error:', e)
  }
}

function prepareGeometry(geometry) {
  const prepared = mergeVertices(geometry, 1e-4)
  prepared.computeVertexNormals()
  prepared.normalizeNormals()
  return prepared
}

function addGeometry(geometry) {
  console.log('[StlViewer] addGeometry, mesh exists:', !!mesh)
  if (!scene || !camera || !controls) {
    pendingGeometry = geometry
    initScene()
    return
  }
  if (mesh) scene.remove(mesh)

  const material = new THREE.MeshPhongMaterial({
    color: new THREE.Color(props.color),
    specular: 0x111111,
    shininess: 80,
    side: THREE.DoubleSide
  })
  mesh = new THREE.Mesh(geometry, material)

  // Center and fit camera to model bounds
  geometry.computeBoundingBox()
  const box = geometry.boundingBox
  const center = new THREE.Vector3()
  box.getCenter(center)
  mesh.position.sub(center)

  const size = new THREE.Vector3()
  box.getSize(size)
  const maxDim = Math.max(size.x, size.y, size.z)
  updateAxes(maxDim)
  const fitHeight = maxDim * 1.8
  camera.position.set(fitHeight * 0.7, fitHeight * 0.7, fitHeight)
  camera.lookAt(0, 0, 0)
  camera.near = 0.1
  camera.far = maxDim * 10
  camera.updateProjectionMatrix()

  controls.target.set(0, 0, 0)
  controls.update()

  scene.add(mesh)
  console.log('[StlViewer] mesh added, scene children:', scene.children.length, 'mesh visible:', mesh.visible)
}

defineExpose({ loadFromUrl, loadFromData, initScene })
</script>

<style scoped>
.stl-viewer {
  width: 100%;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  overflow: hidden;
}
</style>
