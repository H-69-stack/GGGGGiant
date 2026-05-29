<template>
  <div ref="containerRef" class="stl-viewer" :style="{ height: height + 'px' }"></div>
</template>

<script setup>
import { ref, onMounted, onBeforeUnmount, watch } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js'

const props = defineProps({
  url: { type: String, default: '' },
  data: { type: [ArrayBuffer, null], default: null },
  height: { type: [Number, String], default: 400 },
  color: { type: String, default: '#1890ff' }
})

const containerRef = ref(null)
let scene, camera, renderer, controls, mesh

onMounted(() => {
  console.log('[StlViewer] onMounted, url:', props.url)
  initScene()
  if (props.url) loadFromUrl(props.url)
  else if (props.data) loadFromData(props.data)
})

onBeforeUnmount(() => {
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
  console.log('[StlViewer] Scene initialized, renderer attached')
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
  fetch(url)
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
      const geometry = loader.parse(buffer)
      if (!geometry || !geometry.attributes.position || geometry.attributes.position.count === 0) {
        console.error('[StlViewer] Geometry has no vertices')
        return
      }
      console.log('[StlViewer] parsed geometry, vertices:', geometry.attributes.position.count)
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
    const geometry = loader.parse(data)
    if (!geometry || !geometry.attributes.position || geometry.attributes.position.count === 0) {
      console.warn('[StlViewer] Geometry has no vertices, skipping')
      return
    }
    addGeometry(geometry)
  } catch (e) {
    console.error('[StlViewer] Parse error:', e)
  }
}

function addGeometry(geometry) {
  console.log('[StlViewer] addGeometry, mesh exists:', !!mesh)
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
