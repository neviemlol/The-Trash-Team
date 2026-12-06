export async function requestData(path, body, csrfToken) {
  if (document.querySelector('meta[name="binwise-runtime"]')?.content === 'preview') {
    const { previewRequest } = await import('./preview-api.js');
    return previewRequest(path, body);
  }

  const response = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : {
      'Content-Type': 'application/json',
      'X-Binwise-Token': csrfToken
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: 'same-origin',
    signal: AbortSignal.timeout(10000)
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error('The backend returned an unreadable response.');
  }
  if (response.status === 401) {
    // Session missing or expired: back to the sign-in page.
    window.location.replace('/login');
    throw new Error('Your session has ended. Please sign in again.');
  }
  if (!response.ok) throw new Error(data.error || 'Request failed.');
  return data;
}
