/** PRIVATE loopback sandbox adapter; disabled in ordinary/CF Access builds. */
import { IOS_PWA } from "../ios-mode";
export const SANDBOX_AUTH = import.meta.env.VITE_SANDBOX_AUTH === "true";
export const sandboxState = { known: false, authenticated: false, expiresIn: 0, expiresAt: 0 };
type Status = { authenticated: boolean; expires_in?: number };
let expiryTimer: ReturnType<typeof setTimeout> | undefined;
let revision = 0;

async function authRequest(name: "session" | "login" | "logout", body?: unknown): Promise<Status> {
  const res = await fetch(`/api/ledger/auth/${name}`, {
    method: body === undefined ? "GET" : "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
    ...(IOS_PWA && typeof AbortSignal.timeout === "function" ? { signal: AbortSignal.timeout(8000) } : {}),
    headers: { Accept: "application/json", ...(body === undefined ? {} : { "Content-Type": "application/json", "X-Ledger-CSRF": "1" }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!res.ok) throw new Error(res.status === 401 ? "沙盒登入憑證無效或已過期" : "沙盒登入失敗，請確認來源或稍後重試");
  const result = await res.json() as { data: Status };
  return result.data;
}
function update(status: Status, requestedAt = Date.now()) {
  sandboxState.known = true;
  sandboxState.expiresIn = status.expires_in ?? 0;
  sandboxState.expiresAt = requestedAt + (status.authenticated === true ? sandboxState.expiresIn * 1000 : 0);
  sandboxState.authenticated = IOS_PWA ? status.authenticated === true && sandboxState.expiresAt > Date.now() : status.authenticated;
  clearTimeout(expiryTimer);
  if (sandboxState.authenticated) expiryTimer = IOS_PWA
    ? setTimeout(() => { lockSandboxSession(); }, sandboxState.expiresAt - Date.now())
    : setTimeout(() => { void checkSandboxSession(); }, Math.max(1, sandboxState.expiresIn + 1) * 1000);
  if (typeof window !== "undefined") window.dispatchEvent(new Event("sandbox-auth-change"));
}
export function lockSandboxSession() { ++revision; update({ authenticated: false }); }

async function run(name: "session" | "login" | "logout", body?: unknown) {
  const turn = ++revision, requestedAt = Date.now();
  const status = await authRequest(name, body);
  if (IOS_PWA && name === "logout" && status?.authenticated !== false) throw new Error("未能確認登出");
  if (!IOS_PWA || turn === revision) update(status, requestedAt);
}
export async function checkSandboxSession() {
  if (!SANDBOX_AUTH) return;
  const turn = revision + 1;
  try { await run("session"); }
  catch { if (!IOS_PWA || revision === turn) update({ authenticated: false }); }
}
export async function loginSandbox(credential: string) {
  if (!SANDBOX_AUTH) throw new Error("未啟用本機沙盒登入");
  await run("login", { credential });
}
export async function logoutSandbox() {
  if (!SANDBOX_AUTH) return;
  await run("logout", {});
}
