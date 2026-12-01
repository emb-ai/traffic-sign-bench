(() => {
  "use strict";

  const KEY = "tsb-challenge-api";
  const PAGES_HOST = "emb-ai.github.io";

  function normalize(value) {
    if (!value) return "";
    try {
      const url = new URL(String(value).trim(), location.href);
      if (url.protocol !== "http:" && url.protocol !== "https:") return "";
      return url.origin;
    } catch (_) {
      return "";
    }
  }

  function stored() {
    try {
      return localStorage.getItem(KEY) || "";
    } catch (_) {
      return "";
    }
  }

  function remember(origin) {
    try {
      localStorage.setItem(KEY, origin);
    } catch (_) {}
  }

  function forget() {
    try {
      localStorage.removeItem(KEY);
    } catch (_) {}
  }

  const params = new URLSearchParams(location.search);
  const fromQuery = normalize(params.get("api"));
  let origin = "";
  if (fromQuery) {
    origin = fromQuery;
    remember(fromQuery);
  } else {
    origin = normalize(stored());
    if (!origin) {
      const meta = document.querySelector('meta[name="traffic-bench-challenge-api"]');
      origin = normalize(meta && meta.content);
    }
    if (!origin && location.hostname !== PAGES_HOST) origin = location.origin;
  }

  function keepApiOnLinks() {
    if (!origin || location.origin === origin) return;
    document.querySelectorAll("a[href]").forEach((anchor) => {
      const raw = anchor.getAttribute("href");
      if (!raw || /^(#|mailto:|https?:|javascript:)/i.test(raw)) return;
      const url = new URL(raw, location.href);
      if (url.origin !== location.origin) return;
      url.searchParams.set("api", origin);
      anchor.href = `${url.pathname}${url.search}${url.hash}`;
    });
  }

  async function probe(base) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    try {
      const response = await fetch(`${base}/api/health`, {
        cache: "no-store",
        mode: "cors",
        signal: ctrl.signal,
      });
      return response.ok;
    } catch (_) {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  const ready = (async () => {
    if (!origin) return false;
    const ok = await probe(origin);
    if (!ok && location.hostname === PAGES_HOST) {
      forget();
      origin = "";
      return false;
    }
    return ok;
  })();

  function api(path) {
    const clean = String(path || "").replace(/^\//, "");
    return origin ? `${origin}/${clean}` : clean;
  }

  function ws(path) {
    const url = new URL(api(path), location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    return url.toString();
  }

  function fetchApi(path, options) {
    const timeout = options && options.timeout != null ? options.timeout : 8000;
    if (!origin) return Promise.reject(new Error("no-backend"));
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeout);
    return fetch(api(path), {
      cache: "no-store",
      mode: "cors",
      signal: ctrl.signal,
    }).finally(() => clearTimeout(timer));
  }

  if (origin) keepApiOnLinks();

  window.TSB = {
    ready,
    api,
    ws,
    fetch: fetchApi,
    get origin() {
      return origin;
    },
  };
})();
