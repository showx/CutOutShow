export async function workspaceFetch(path, options) {
  const response = await fetch(path, options)
  if (response.status === 401) window.dispatchEvent(new Event('workbench:signin-required'))
  return response
}
