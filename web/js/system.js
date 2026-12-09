// Textos que mudam com o sistema do computador onde o monitor roda (macOS ou Windows).
// O backend informa o sistema em /api/state: app.os ("macos" | "windows") e app.device ("Mac" | "computador").

import { store } from "./store.js";

const app = () => (store.state && store.state.app) || {};

export const isWindows = () => app().os === "windows";

/** Substantivo para as frases: "este Mac", "deste computador". */
export const device = () => app().device || "Mac";

/** Motores de teste de velocidade disponíveis neste computador. */
export const speedEngines = () => (store.state && store.state.speedtest && store.state.speedtest.engines) || ["cloudflare", "apple"];
