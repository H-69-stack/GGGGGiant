/**
 * 全局按钮分层交互反馈控制器
 * - Tier 1（实心蓝/绿/橙/灰、primary plain、原生蓝主按钮）：
 *   按下波纹下沉 -> 异步流光 -> 1.2s完成瞬态 -> 柔和浅底+绿勾已操作常驻态（同区改参自动复位）
 * - Tier 2（默认白按钮、非 primary plain/link/text、原生白操作按钮）：
 *   按下波纹下沉 -> 异步流光 -> 1.2s绿框绿勾瞬态（随后恢复原样）
 * - Tier 3（danger 危险、圆形图标、视图/导航/切换控件）：
 *   仅按下波纹下沉（绝不打绿勾、不留常驻态）
 * - .el-upload 内按钮：点击时先仅波纹（避免取消选文件误打绿勾），一旦进入 .is-loading 由全局观察器自动接管
 */

const TIER1_SOLID_SELECTOR = [
  '.el-button--primary:not(.is-link):not(.is-text)',
  '.el-button--success:not(.is-link):not(.is-text):not(.is-plain)',
  '.el-button--warning:not(.is-link):not(.is-text):not(.is-plain)',
  '.el-button--info:not(.is-link):not(.is-text):not(.is-plain)',
  'button.action-btn.primary',
  'button.analyze-btn',
  'button.guide-start-btn',
  'button.btn-primary',
  'button[data-primary-action="true"]',
].join(', ')

const TIER2_FLASH_SELECTOR = [
  '.el-button:not(.el-button--primary):not(.el-button--success):not(.el-button--warning):not(.el-button--danger):not(.el-button--info):not(.is-circle)',
  '.el-button--success.is-plain',
  '.el-button--warning.is-plain',
  '.el-button--info.is-plain',
  '.el-button.is-link:not(.el-button--danger)',
  '.el-button.is-text:not(.el-button--danger)',
  'button.action-btn:not(.primary)',
  'button.rec-reset-btn',
  'button.guide-secondary-btn',
  'button[data-secondary-action="true"]',
].join(', ')

const TIER3_PRESS_ONLY_SELECTOR = [
  '.el-button--danger',
  '.el-button.is-circle',
  '[data-press-only="true"]',
  'button.vp-preset-btn',
  'button.vp-tool-btn',
  'button.algo-card',
  'button.seg-mini-btn',
  'button.seg-btn:not([data-primary-action="true"]):not([data-secondary-action="true"])',
  'button.step-nav-item',
  'button.collapse-card-btn',
  'button.db-list-toggle',
  'button.table-toggle-btn',
  'button.panel-icon-btn',
  'button.cs-close',
  'button.db-row-btn',
  'button.design-pill',
  'button.step',
].join(', ')

const LOCAL_SCOPE_SELECTOR =
  '.param-block, .save-meta, .form-group, .control-group, .key-form, .wf-card-body, .el-form-item, .save-bar, .split-correction, .manual-row, .thk-inputs, .section, section'

const CARD_SCOPE_SELECTOR =
  '.mode-card, .el-card, .page-card, .section-card, .panel-card, .wf-card, form, .el-form'

const CARD_FOOTER_ACTION_SELECTOR = [
  '.run-row .gt-btn-acted',
  '.run-row .gt-btn-flash-ok',
  '.save-actions .gt-btn-acted',
  '.save-actions .gt-btn-flash-ok',
  '.save-bar .gt-btn-acted',
  '.save-bar .gt-btn-flash-ok',
  '.submit-bar .gt-btn-acted',
  '.submit-bar .gt-btn-flash-ok',
  'button[type="submit"].gt-btn-acted',
  'button[type="submit"].gt-btn-flash-ok',
  '.action-bar .gt-btn-acted',
  '.action-bar .gt-btn-flash-ok',
].join(', ')

const EP_CONTROL_CLICK_SELECTOR = [
  '.el-input-number__increase',
  '.el-input-number__decrease',
  '.el-slider',
  '.el-switch',
  '.el-radio',
  '.el-checkbox',
  '.el-select-dropdown__item',
].join(', ')

const FLASH_DURATION_MS = 1200
const BUSY_MAX_MS = 15 * 60 * 1000

let installed = false
let lastErrorToastAt = 0
let lastWarningToastAt = 0
const buttonStates = new WeakMap()

function getOrCreateState(btn) {
  let state = buttonStates.get(btn)
  if (!state) {
    state = {
      flashTimer: null,
      checkTimer: null,
      busyFinishTimer: null,
      busyTimeoutTimer: null,
      observer: null,
    }
    buttonStates.set(btn, state)
  }
  return state
}

function clearTimersAndObserver(state) {
  if (state.flashTimer) {
    clearTimeout(state.flashTimer)
    state.flashTimer = null
  }
  if (state.checkTimer) {
    clearTimeout(state.checkTimer)
    state.checkTimer = null
  }
  if (state.busyFinishTimer) {
    clearTimeout(state.busyFinishTimer)
    state.busyFinishTimer = null
  }
  if (state.busyTimeoutTimer) {
    clearTimeout(state.busyTimeoutTimer)
    state.busyTimeoutTimer = null
  }
  if (state.observer) {
    state.observer.disconnect()
    state.observer = null
  }
}

function isDisabledOrBusy(btn) {
  return (
    btn.disabled ||
    btn.getAttribute('aria-disabled') === 'true' ||
    btn.classList.contains('is-disabled') ||
    btn.classList.contains('is-loading')
  )
}

function classifyButton(target) {
  if (!target || !(target instanceof Element)) return null
  const btn = target.closest('button, .el-button')
  if (!btn) return null
  if (btn.hasAttribute('data-no-feedback')) return null
  if (isDisabledOrBusy(btn)) return null

  let mode = null
  if (btn.matches(TIER3_PRESS_ONLY_SELECTOR)) {
    mode = 'press-only'
  } else if (btn.closest('.el-upload')) {
    // 上传触发按钮点击瞬间只播波纹；真正选完文件进入 .is-loading 后由全局观察器接管
    mode = 'press-only'
  } else if (btn.hasAttribute('data-flash-only')) {
    mode = 'flash-only'
  } else if (btn.matches(TIER1_SOLID_SELECTOR)) {
    mode = 'solid-acted'
  } else if (btn.matches(TIER2_FLASH_SELECTOR)) {
    mode = 'flash-only'
  } else {
    return null
  }

  return { btn, mode }
}

function spawnRipple(btn, event) {
  // link/text 按钮默认无 overflow:hidden，跳过大圆形波纹避免外溢遮挡文字
  if (btn.classList.contains('is-link') || btn.classList.contains('is-text')) {
    return
  }
  const rect = btn.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return

  const size = Math.max(rect.width, rect.height)
  const x = event.clientX - rect.left
  const y = event.clientY - rect.top

  const ripple = document.createElement('span')
  ripple.className = 'gt-btn-ripple'
  ripple.style.width = `${size}px`
  ripple.style.height = `${size}px`
  ripple.style.left = `${x}px`
  ripple.style.top = `${y}px`

  btn.appendChild(ripple)
  const remove = () => {
    if (ripple.parentNode) ripple.parentNode.removeChild(ripple)
  }
  ripple.addEventListener('animationend', remove, { once: true })
  setTimeout(remove, 650)
}

function triggerSuccessFlash(btn, flashOnly) {
  if (!btn.isConnected) return
  if (btn.classList.contains('is-loading') || btn.classList.contains('gt-btn-busy')) return

  const state = getOrCreateState(btn)
  if (state.flashTimer) {
    clearTimeout(state.flashTimer)
    state.flashTimer = null
  }

  btn.classList.remove('gt-btn-acted', 'gt-btn-flash-ok')
  // 强制重排以重新触发短绿勾入场动效
  void btn.offsetWidth
  btn.classList.add('gt-btn-flash-ok')

  state.flashTimer = setTimeout(() => {
    state.flashTimer = null
    btn.classList.remove('gt-btn-flash-ok')
    if (
      !flashOnly &&
      btn.isConnected &&
      !btn.classList.contains('is-loading') &&
      !btn.classList.contains('gt-btn-busy')
    ) {
      btn.classList.add('gt-btn-acted')
    }
  }, FLASH_DURATION_MS)
}

function enterBusyTracking(btn, clickAt, flashOnly) {
  const state = getOrCreateState(btn)
  clearTimersAndObserver(state)
  btn.classList.remove('gt-btn-acted', 'gt-btn-flash-ok')
  btn.classList.add('gt-btn-busy')

  const finishBusy = () => {
    if (state.observer) {
      state.observer.disconnect()
      state.observer = null
    }
    if (state.busyTimeoutTimer) {
      clearTimeout(state.busyTimeoutTimer)
      state.busyTimeoutTimer = null
    }
    btn.classList.remove('gt-btn-busy')
    if (!btn.isConnected) return

    // 留出 80ms 等待接口失败时的 ElMessage.error 挂载完成
    state.busyFinishTimer = setTimeout(() => {
      state.busyFinishTimer = null
      if (!btn.isConnected || btn.classList.contains('is-loading')) return
      if (lastErrorToastAt >= clickAt - 50) return
      triggerSuccessFlash(btn, flashOnly)
    }, 80)
  }

  const observer = new MutationObserver(() => {
    if (!btn.isConnected) {
      clearTimersAndObserver(state)
      btn.classList.remove('gt-btn-busy')
      return
    }
    const stillBusy =
      btn.classList.contains('is-loading') ||
      btn.disabled ||
      btn.classList.contains('is-disabled')
    if (!stillBusy) {
      finishBusy()
    }
  })
  observer.observe(btn, {
    attributes: true,
    attributeFilter: ['class', 'disabled'],
  })
  state.observer = observer

  // 最长 15 分钟兜底清理，防止异常按钮一直监听
  state.busyTimeoutTimer = setTimeout(() => {
    if (state.observer) {
      state.observer.disconnect()
      state.observer = null
    }
    state.busyTimeoutTimer = null
    btn.classList.remove('gt-btn-busy')
  }, BUSY_MAX_MS)
}

function clearFeedbackOnElement(el) {
  if (!el) return
  el.classList.remove('gt-btn-acted', 'gt-btn-flash-ok')
  const state = buttonStates.get(el)
  if (state && state.flashTimer) {
    clearTimeout(state.flashTimer)
    state.flashTimer = null
  }
}

function resetScopeButtons(target) {
  if (!target || !(target instanceof Element)) return
  // 忽略点击任何按钮自身引发的冒泡，防止刚触发就自清
  if (target.closest('button, .el-button')) return

  const localScope = target.closest(LOCAL_SCOPE_SELECTOR)
  const cardScope = target.closest(CARD_SCOPE_SELECTOR)

  if (localScope) {
    localScope
      .querySelectorAll('.gt-btn-acted, .gt-btn-flash-ok')
      .forEach(clearFeedbackOnElement)
    // 同卡片下若有底部主执行按钮，同步复位提醒用户重新运行/保存
    if (cardScope && cardScope !== localScope) {
      cardScope
        .querySelectorAll(CARD_FOOTER_ACTION_SELECTOR)
        .forEach(clearFeedbackOnElement)
    }
  } else if (cardScope) {
    cardScope
      .querySelectorAll('.gt-btn-acted, .gt-btn-flash-ok')
      .forEach(clearFeedbackOnElement)
  }
}

function inspectToastNode(node) {
  if (!node || node.nodeType !== 1) return
  const now = Date.now()
  if (node.classList?.contains('el-message--error') || node.querySelector?.('.el-message--error')) {
    lastErrorToastAt = now
  }
  if (node.classList?.contains('el-message--warning') || node.querySelector?.('.el-message--warning')) {
    lastWarningToastAt = now
  }
}

function trackExternalLoadingButton(btn) {
  if (!(btn instanceof Element)) return
  if (!btn.matches('.el-button') || !btn.classList.contains('is-loading')) return
  if (btn.classList.contains('gt-btn-busy')) return
  if (btn.hasAttribute('data-no-feedback')) return
  if (btn.matches(TIER3_PRESS_ONLY_SELECTOR)) return

  const flashOnly =
    btn.hasAttribute('data-flash-only') || !btn.matches(TIER1_SOLID_SELECTOR)
  enterBusyTracking(btn, Date.now(), flashOnly)
}

export function installGlobalPrimaryButtonFeedback() {
  if (installed || typeof window === 'undefined' || typeof document === 'undefined') {
    return
  }
  installed = true

  // 监听 Element Plus 错误/警告 toast，防止校验失败或请求报错时误打绿勾
  const toastObserver = new MutationObserver((mutations) => {
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        inspectToastNode(node)
      }
    }
  })

  // 监听外部异步触发的 .is-loading（例如 el-upload 选完文件后才开始上传/分析的按钮）
  const loadingObserver = new MutationObserver((mutations) => {
    for (const m of mutations) {
      if (m.type === 'attributes' && m.attributeName === 'class') {
        trackExternalLoadingButton(m.target)
      }
    }
  })

  if (document.body) {
    toastObserver.observe(document.body, { childList: true })
    loadingObserver.observe(document.body, {
      subtree: true,
      attributes: true,
      attributeFilter: ['class'],
    })
  }

  // 第一段：按下瞬间在指针位置扩散波纹
  document.addEventListener(
    'pointerdown',
    (e) => {
      if (e.button !== 0) return
      const info = classifyButton(e.target)
      if (!info) return
      spawnRipple(info.btn, e)
    },
    true,
  )

  // 第二、三段：点击流转（异步流光等待 / 同步瞬时绿勾 -> 柔和已操作态）
  document.addEventListener(
    'click',
    (e) => {
      // 处理 Element Plus 控件点击引起的同区域参数改动复位
      if (e.target instanceof Element) {
        const epCtrl = e.target.closest(EP_CONTROL_CLICK_SELECTOR)
        if (epCtrl) {
          resetScopeButtons(epCtrl)
        }
      }

      const info = classifyButton(e.target)
      if (!info || info.mode === 'press-only') return

      const { btn, mode } = info
      const flashOnly = mode === 'flash-only'
      const clickAt = Date.now()
      const state = getOrCreateState(btn)
      clearTimersAndObserver(state)
      btn.classList.remove('gt-btn-busy')

      const evaluate = () => {
        if (!btn.isConnected) return
        const isBusyNow =
          btn.classList.contains('is-loading') ||
          btn.disabled ||
          btn.classList.contains('is-disabled')
        if (isBusyNow) {
          enterBusyTracking(btn, clickAt, flashOnly)
          return false
        }
        return true
      }

      // 下一帧做第一次忙态检测，70ms 后二次兜底捕获 async 开始
      requestAnimationFrame(() => {
        if (!evaluate()) return
        state.checkTimer = setTimeout(() => {
          state.checkTimer = null
          if (!evaluate()) return
          if (lastErrorToastAt >= clickAt - 50 || lastWarningToastAt >= clickAt - 50) {
            return
          }
          triggerSuccessFlash(btn, flashOnly)
        }, 70)
      })
    },
    false,
  )

  // 参数输入/改变时自动复位同区域按钮的“已操作”态
  document.addEventListener(
    'input',
    (e) => {
      resetScopeButtons(e.target)
    },
    true,
  )
  document.addEventListener(
    'change',
    (e) => {
      resetScopeButtons(e.target)
    },
    true,
  )
}
