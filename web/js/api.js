// Chamadas à API local. Erros viram ApiError com a mensagem que o backend mandou.

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(method, path, body) {
  const init = { method, headers: { "X-Requested-With": "netmon" }, cache: "no-store" };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (err) {
    throw new ApiError("Sem resposta do monitor. Ele ainda está em execução neste computador?", 0);
  }
  let data = null;
  try { data = await res.json(); } catch (err) { /* resposta sem JSON */ }
  if (!res.ok) throw new ApiError((data && data.error) || "Erro " + res.status + " ao falar com o monitor.", res.status);
  return data;
}

export const api = {
  get: (path) => request("GET", path),
  post: (path, body = {}) => request("POST", path, body),
  put: (path, body) => request("PUT", path, body),
  del: (path) => request("DELETE", path),
};
