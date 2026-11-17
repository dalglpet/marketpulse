// Talking to the local Market Pulse server.

let csrfHeader = "X-Market-Pulse";

export function configureApi(headerName) {
  if (typeof headerName === "string" && headerName) csrfHeader = headerName;
}

async function errorFrom(resp) {
  let message = `The server returned an error (${resp.status}).`;
  try {
    const body = await resp.json();
    if (body && typeof body.error === "string") message = body.error;
  } catch { /* not JSON */ }
  const err = new Error(message);
  err.status = resp.status;
  return err;
}

export async function getJSON(url, { signal } = {}) {
  const resp = await fetch(url, { signal, headers: { Accept: "application/json" } });
  if (!resp.ok) throw await errorFrom(resp);
  return resp.json();
}

/**
 * POST JSON and read the newline-delimited JSON stream that comes back,
 * calling onEvent for each event as it arrives.
 */
export async function streamPost(url, body, onEvent, { signal } = {}) {
  const resp = await fetch(url, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json", [csrfHeader]: "1" },
    body: JSON.stringify(body || {}),
  });
  if (!resp.ok) throw await errorFrom(resp);

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let newline;
    while ((newline = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, newline).trim();
      buffer = buffer.slice(newline + 1);
      if (!line) continue;
      let event;
      try { event = JSON.parse(line); } catch { continue; }
      if (event && event.type !== "ping") onEvent(event);
    }
  }
}
