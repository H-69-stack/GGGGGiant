<template>
  <div class="pp-chart-container">
    <canvas ref="canvasRef"></canvas>
  </div>
</template>

<script setup>
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { Chart, registerables } from 'chart.js'

Chart.register(...registerables)

const props = defineProps({
  type: { type: String, default: 'perimeter' }, // 'perimeter' | 'thickness'
  sections: { type: Array, default: () => [] },
  thicknessStats: { type: Object, default: null },
})

const emit = defineEmits(['hover-section', 'click-section'])

const canvasRef = ref(null)
let chart = null

const chartColors = {
  perimeter: '#1478ff',
  perimeterBg: 'rgba(20,120,255,0.1)',
  thickness: '#28b45a',
  thicknessBg: 'rgba(40,180,90,0.1)',
  median: '#f5be2d',
  hover: '#ffdd00',
  grid: '#32445d',
  text: '#9fb0c7',
  tooltipBg: 'rgba(16,23,34,0.9)',
  tooltipText: '#e7edf7',
  tooltipBody: '#9fb0c7',
  tooltipBorder: '#32445d',
}

const chartDefaults = {
  responsive: true,
  maintainAspectRatio: false,
  animation: { duration: 400 },
  plugins: {
    legend: { display: false },
    tooltip: {
      enabled: true,
      backgroundColor: chartColors.tooltipBg,
      titleColor: chartColors.tooltipText,
      bodyColor: chartColors.tooltipBody,
      borderColor: chartColors.tooltipBorder,
      borderWidth: 1,
      cornerRadius: 4,
    },
  },
  scales: {
    x: {
      grid: { color: chartColors.grid },
      ticks: { color: chartColors.text, font: { size: 10 } },
    },
    y: {
      grid: { color: chartColors.grid },
      ticks: { color: chartColors.text, font: { size: 10 } },
    },
  },
}

onMounted(() => {
  renderChart()
})

onBeforeUnmount(() => {
  if (chart) chart.destroy()
})

watch([() => props.sections, () => props.thicknessStats], () => {
  renderChart()
}, { deep: true })

function renderChart() {
  if (!canvasRef.value || !props.sections.length) return
  if (chart) chart.destroy()

  const ctx = canvasRef.value.getContext('2d')

  if (props.type === 'perimeter') {
    renderPerimeterChart(ctx)
  } else {
    renderThicknessChart(ctx)
  }
}

function renderPerimeterChart(ctx) {
  const labels = props.sections.map(s => s.cumulative_length?.toFixed(0) || '0')
  const data = props.sections.map(s => s.perimeter || 0)

  chart = new Chart(ctx, {
    type: 'line',
    data: {
      labels,
      datasets: [{
        data,
        borderColor: chartColors.perimeter,
        backgroundColor: chartColors.perimeterBg,
        borderWidth: 1.5,
        pointRadius: 0,
        pointHoverRadius: 4,
        pointHoverBackgroundColor: chartColors.hover,
        fill: true,
        tension: 0.2,
      }],
    },
    options: {
      ...chartDefaults,
      interaction: { mode: 'index', intersect: false },
      onHover: (event, elements) => {
        if (elements.length > 0) {
          emit('hover-section', elements[0].index)
        } else {
          emit('hover-section', -1)
        }
      },
      onClick: (event, elements) => {
        if (elements.length > 0) {
          emit('click-section', elements[0].index)
        }
      },
      scales: {
        ...chartDefaults.scales,
        x: {
          ...chartDefaults.scales.x,
          title: { display: true, text: '累计长度 (mm)', color: chartColors.text, font: { size: 10 } }
        },
        y: {
          ...chartDefaults.scales.y,
          title: { display: true, text: '周长 (mm)', color: chartColors.text, font: { size: 10 } }
        },
      },
    },
  })
}

function renderThicknessChart(ctx) {
  const valid = props.sections.filter(s => s.wall_thickness != null)
  if (!valid.length) return

  const labels = valid.map(s => s.cumulative_length?.toFixed(0) || '0')
  const data = valid.map(s => s.wall_thickness || 0)
  const medianVal = props.thicknessStats?.median_mm

  const datasets = [{
    data,
    borderColor: chartColors.thickness,
    backgroundColor: chartColors.thicknessBg,
    borderWidth: 1.5,
    pointRadius: 0,
    pointHoverRadius: 4,
    pointHoverBackgroundColor: chartColors.hover,
    fill: true,
    tension: 0.2,
  }]

  if (medianVal != null) {
    datasets.push({
      data: Array(labels.length).fill(medianVal),
      borderColor: chartColors.median,
      borderWidth: 1.5,
      borderDash: [6, 3],
      pointRadius: 0,
      fill: false,
    })
  }

  chart = new Chart(ctx, {
    type: 'line',
    data: { labels, datasets },
    options: {
      ...chartDefaults,
      interaction: { mode: 'index', intersect: false },
      onHover: (event, elements) => {
        if (elements.length > 0) {
          // Map back to original index
          const chartIdx = elements[0].index
          const sec = valid[chartIdx]
          const realIdx = props.sections.indexOf(sec)
          emit('hover-section', realIdx >= 0 ? realIdx : chartIdx)
        } else {
          emit('hover-section', -1)
        }
      },
      onClick: (event, elements) => {
        const chartIdx = elements.length > 0 ? elements[0].index : -1
        if (chartIdx >= 0) {
          const sec = valid[chartIdx]
          const realIdx = props.sections.indexOf(sec)
          emit('click-section', realIdx >= 0 ? realIdx : chartIdx)
        }
      },
      scales: {
        ...chartDefaults.scales,
        x: {
          ...chartDefaults.scales.x,
          title: { display: true, text: '累计长度 (mm)', color: chartColors.text, font: { size: 10 } }
        },
        y: {
          ...chartDefaults.scales.y,
          title: { display: true, text: '壁厚 (mm)', color: chartColors.text, font: { size: 10 } }
        },
      },
      plugins: {
        ...chartDefaults.plugins,
        legend: {
          display: medianVal != null,
          labels: {
            color: chartColors.text,
            font: { size: 10 },
            usePointStyle: true,
            generateLabels: () => [{
              text: `中位数 ${medianVal?.toFixed(3)} mm`,
              fillStyle: chartColors.median,
              strokeStyle: chartColors.median,
              lineWidth: 1.5,
              lineDash: [6, 3]
            }]
          }
        },
      },
    },
  })
}
</script>

<style scoped>
.pp-chart-container {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 250px;
  background: rgba(16, 23, 34, 0.5);
  border-radius: 8px;
  padding: 8px;
}
</style>
