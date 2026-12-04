export async function workspaceFetch(path, options) {
  const response = await fetch(path, options)
  if (response.status === 401) window.dispatchEvent(new Event('workbench:signin-required'))
  if (response.status === 403) window.dispatchEvent(new Event('workbench:access-denied'))
  return response
}
