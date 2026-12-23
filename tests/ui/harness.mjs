// Mounts ui/dist/index.mjs in jsdom against a scripted fake of the plugin's HTTP API.
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><div id=root></div>", { pretendToBeVisual: true });
for (const k of ["window", "document", "navigator", "HTMLElement", "Node", "Event", "MouseEvent"]) {
	Object.defineProperty(globalThis, k, { value: dom.window[k] ?? dom.window, configurable: true, writable: true });
}
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const Page = (await import("../../ui/dist/index.mjs")).default;

export class HttpError extends Error {
	constructor(status, body) { super(`HTTP ${status}`); this.status = status; this.body = JSON.stringify(body); }
}

export async function settle() {
	for (let i = 0; i < 5; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

/** routes: { "GET /status": (query, body) => json | throws HttpError }. Calls are recorded. */
export function mount(routes) {
	const calls = [];
	const call = (method) => async (url, body) => {
		const u = new URL(url, "http://x");
		const path = u.pathname.replace("/api/apps/memory-sync", "");
		const h = routes[`${method} ${path}`];
		calls.push({ method, path, query: Object.fromEntries(u.searchParams), body });
		if (!h) throw new HttpError(404, { error: `no route ${method} ${path}` });
		return h(Object.fromEntries(u.searchParams), body);
	};
	globalThis.__api = { get: call("GET"), post: call("POST"), put: call("PUT") };
	const host = document.createElement("div");
	document.body.appendChild(host);
	const root = createRoot(host);
	return {
		calls, host,
		async render() { await act(async () => { root.render(createElement(Page)); }); await settle(); },
		async unmount() { await act(async () => root.unmount()); host.remove(); },
		text: () => host.textContent,
		button: (label) => [...host.querySelectorAll("button")].find((b) => b.textContent.trim().startsWith(label)),
		async click(el) {
			if (!el) throw new Error("element not found");
			await act(async () => { el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true })); });
			await settle();
		},
		async type(el, value) {
			const set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value").set;
			await act(async () => { set.call(el, value); el.dispatchEvent(new dom.window.Event("input", { bubbles: true })); });
		},
	};
}
