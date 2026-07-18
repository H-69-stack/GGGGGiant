/** 触发浏览器保存已获取的二进制响应（需调用方用带鉴权的 api/axios 请求）。 */
export function saveBlob(data, filename) {
  const blob = data instanceof Blob ? data : new Blob([data])
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.setAttribute('download', filename)
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.URL.revokeObjectURL(url)
}
