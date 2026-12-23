// Memory Sync page (design section 5, layout option A: one row shape everywhere).
// Plain ESM, no build step: React from the host, `useAppApi` from the App Kit, so every
// call stays inside `permissions.api`. Peer text is always a text child, never HTML.
import { useAppApi } from "@kirocrew/app-sdk";
import { useCallback, useEffect, useState } from "react";
import { jsx, jsxs, Fragment } from "react/jsx-runtime";

const BASE = "/api/apps/memory-sync";

// ---------------------------------------------------------------- look
const s = {
	page: { padding: "20px 24px", background: "var(--bg)", color: "var(--text)", fontFamily: "var(--font-body)", maxWidth: 1100, fontSize: 13 },
	h1: { fontSize: 20, margin: 0 },
	h2: { fontSize: 15, margin: "24px 0 8px 0" },
	h3: { fontSize: 13, fontWeight: 600, margin: "14px 0 6px 0" },
	muted: { color: "var(--muted)", fontSize: 12 },
	row: { display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" },
	spread: { display: "flex", gap: 8, alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" },
	bar: { background: "var(--card)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "10px 12px", marginBottom: 8 },
	btn: { background: "var(--bg-elevated)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", fontSize: 12 },
	primary: { background: "var(--accent)", color: "var(--accent-fg)", border: "1px solid var(--accent)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", fontSize: 12 },
	banner: (tone) => ({ background: `var(--${tone}-subtle, var(--card))`, color: "var(--text)", border: `1px solid var(--${tone})`, borderRadius: 8, padding: "8px 12px", margin: "10px 0" }),
	tab: (on) => ({ background: on ? "var(--accent-subtle)" : "var(--bg-elevated)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 6, padding: "4px 10px", cursor: "pointer", fontSize: 12, fontWeight: on ? 600 : 400 }),
	list: { borderTop: "1px solid var(--border)" },
	item: { borderBottom: "1px solid var(--border)", padding: "8px 2px" },
	key: { fontFamily: "var(--mono)", fontSize: 12, wordBreak: "break-all" },
	text: { whiteSpace: "pre-wrap", wordBreak: "break-word" },
	role: { fontSize: 11, fontWeight: 600, padding: "1px 8px", borderRadius: 999, background: "var(--accent-subtle)", color: "var(--text)" },
	badge: { fontSize: 11, padding: "1px 6px", borderRadius: 4, background: "var(--accent-subtle)", color: "var(--text)", flex: "none" },
	diff: { whiteSpace: "pre-wrap", wordBreak: "break-word", background: "var(--bg-elevated)", color: "var(--text)", borderRadius: 6, padding: 8, margin: "6px 0" },
	added: { background: "var(--accent-subtle)", color: "var(--ok)" },
	removed: { color: "var(--danger)", textDecoration: "line-through" },
	input: { background: "var(--bg-elevated)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 4, padding: "3px 6px", fontSize: 12 },
	fold: { marginTop: 24 },
	foldTitle: { fontSize: 15, fontWeight: 600, cursor: "pointer" },
};

// ---------------------------------------------------------------- words
function friendlyTime(d) {
	if (!d || isNaN(d.getTime())) return "—";
	const now = new Date();
	const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
	if (d.toDateString() === now.toDateString()) return `Today ${time}`;
	const y = new Date(now); y.setDate(now.getDate() - 1);
	if (d.toDateString() === y.toDateString()) return `Yesterday ${time}`;
	return `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
}
const fromEpoch = (e) => (e ? new Date(e * 1000) : null);
// The run log writes "2026-12-22T12:32:27-0800"; make the offset parseable everywhere.
const fromLog = (t) => (t ? new Date(String(t).replace(/([+-]\d{2})(\d{2})$/, "$1:$2")) : null);
// Conflict times arrive as "2026-12-22 20:22 UTC".
function fromUtcText(text) {
	const m = /^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC$/.exec(text || "");
	return m ? new Date(`${m[1]}T${m[2]}:00Z`) : null;
}

const STATUS = { ok: "Synced", failed: "Failed", refused: "Refused", busy: "Busy" };
const TRIGGER = { manual: "by you", schedule: "on schedule" };
const KIND = { facts: "fact", lessons: "lesson", episodes: "episode", md: "file", kb: "document" };

// "store/x/facts:pref.a" -> { kind: "fact", key: "pref.a", store: "x" }
function splitIdent(ident) {
	let rest = String(ident || ""), store = "";
	const m = /^store\/([^/]+)\/(.*)$/.exec(rest);
	if (m) { store = m[1]; rest = m[2]; }
	const i = rest.indexOf(":");
	const kind = i > 0 ? rest.slice(0, i) : "";
	let key = i > 0 ? rest.slice(i + 1) : rest;
	if (kind === "episodes") key = key.slice(0, 12) + "…";
	return { kind: KIND[kind] || kind || "item", key, store };
}

function errorText(e) {
	if (e && typeof e.body === "string") {
		try {
			const b = JSON.parse(e.body);
			if (b && typeof b.error === "string") return b.error;
		} catch {}
		return `The request failed (${e.status}).`;
	}
	return e && e.message ? e.message : "The request failed.";
}

function useMsApi() {
	const api = useAppApi();
	return {
		get: (p, q) => api.get(BASE + p + (q ? "?" + new URLSearchParams(q).toString() : "")),
		post: (p, b) => api.post(BASE + p, b || {}),
		put: (p, b) => api.put(BASE + p, b || {}),
	};
}

// ---------------------------------------------------------------- parts
// A button that shows its work: while the click's promise runs it is disabled and reads
// `working` (default "Working…"); when it resolves it reads "Done ✓" for two seconds.
function Btn({ onClick, children, primary, disabled, working }) {
	const [state, setState] = useState("idle");
	const click = () => {
		if (state === "pending") return;
		const out = onClick && onClick();
		if (!out || typeof out.then !== "function") return;
		setState("pending");
		out.then(() => {
			setState("done");
			setTimeout(() => setState((v) => (v === "done" ? "idle" : v)), 2000);
		}, () => setState("idle"));
	};
	const label = state === "pending" ? (working || "Working…") : state === "done" ? "Done ✓" : children;
	const base = primary ? s.primary : s.btn;
	const style = state === "pending" || disabled ? { ...base, opacity: 0.6, cursor: "default" } : base;
	return jsx("button", { type: "button", style, onClick: click, disabled: disabled || state === "pending", "aria-busy": state === "pending", children: label });
}

// Multi-select for one list: a set of idents, kept to the idents still listed.
function useSelection(items) {
	const [picked, setPicked] = useState(new Set());
	const live = new Set(items || []);
	const selected = [...picked].filter((i) => live.has(i));
	return {
		selected,
		has: (i) => picked.has(i),
		toggle: (i) => { const n = new Set(picked); n.has(i) ? n.delete(i) : n.add(i); setPicked(n); },
		all: (on) => setPicked(on ? new Set(items) : new Set()),
		clear: () => setPicked(new Set()),
	};
}

// Run one request per ident, one after another, so a failure names the item it stopped at.
async function eachInTurn(idents, call, onStep) {
	let done = 0;
	for (const ident of idents) {
		await call(ident);
		done += 1;
		if (onStep) onStep(done);
	}
}

// The select-all line above a list, and the actions for the selected rows.
function BulkBar({ sel, total, actions }) {
	const n = sel.selected.length;
	const allOn = n > 0 && n === total;
	return jsxs("div", { style: { ...s.spread, padding: "6px 2px" }, children: [
		jsxs("label", { style: { ...s.row, cursor: "pointer" }, children: [
			jsx("input", { type: "checkbox", checked: allOn, ref: (el) => { if (el) el.indeterminate = n > 0 && !allOn; }, onChange: () => sel.all(!allOn) }),
			n ? `${n} of ${total} selected` : `Select all ${total}`,
		] }),
		n ? jsxs("div", { style: s.row, children: [...actions(sel.selected), jsx(Btn, { onClick: () => { sel.clear(); }, children: "Clear" })] }) : null,
	] });
}

// The one row shape every list uses: badge, key, a line under it, actions on the right.
// `selKey` is what the selection tracks when that is not the ident (saved documents use
// their file name); `label` replaces the key text (a document's title).
function ItemRow({ ident, line, actions, children, sel, selKey, label }) {
	const id = splitIdent(ident);
	const shown = label || id.key;
	const pick = selKey || ident;
	return jsxs("div", { style: s.item, children: [
		jsxs("div", { style: s.spread, children: [
			jsxs("div", { style: { ...s.row, flex: "1 1 320px", minWidth: 0 }, children: [
				sel ? jsx("input", { type: "checkbox", "aria-label": `Select ${shown}`, checked: sel.has(pick), onChange: () => sel.toggle(pick) }) : null,
				jsx("span", { style: s.badge, children: id.store ? `${id.kind} · ${id.store}` : id.kind }),
				jsx("span", { style: s.key, title: ident, children: shown }),
			] }),
			actions ? jsx("div", { style: s.row, children: actions }) : null,
		] }),
		line ? jsx("div", { style: { ...s.muted, marginTop: 3 }, children: line }) : null,
		children,
	] });
}

function Empty({ children }) {
	return jsx("div", { style: { ...s.muted, padding: "10px 2px" }, children });
}

function RemoteBar({ r, paused, onRun, busy }) {
	const last = r.last_run;
	const reachable = r.tunnel === "connected";
	const lastText = last ? `${STATUS[last.status] || last.status} ${friendlyTime(fromLog(last.time))}` : "Never synced";
	const next = paused ? "Paused" : r.next_run ? `Next ${friendlyTime(fromEpoch(r.next_run))}` : "";
	return jsxs("div", { style: s.bar, children: [
		jsxs("div", { style: s.spread, children: [
			jsxs("div", { children: [
				jsx("span", { style: { fontWeight: 600 }, children: r.name }),
				jsx("span", { style: s.muted, children: ` · ${reachable ? "Reachable" : `Unreachable (last success ${friendlyTime(fromEpoch(r.last_ok))})`} · ${lastText}${next ? " · " + next : ""}` }),
			] }),
			jsx(Btn, { primary: true, disabled: !reachable || busy, working: "Syncing…", onClick: () => onRun(r.id), children: busy ? "A sync is running…" : "Sync now" }),
		] }),
		last && last.needs_confirm ? jsxs("div", { style: { ...s.spread, marginTop: 6 }, children: [
			jsx("div", { style: s.text, children: `${last.message.replace(/ Nothing was changed; confirm to go ahead\.$/, "")}. Nothing was changed yet.` }),
			jsx(Btn, { primary: true, disabled: !reachable || busy, working: "Syncing…", onClick: () => onRun(r.id, true), children: "Sync anyway" }),
		] })
		: last && last.incompatible ? jsxs("div", { style: { ...s.banner("warning"), borderColor: "var(--warning, var(--danger))" }, children: [
			jsx("div", { style: { fontWeight: 600 }, children: `${r.name} needs a different version of Memory Sync` }),
			jsx("div", { style: s.text, children: last.message }),
		] })
		: last && last.status !== "ok" && last.message ? jsx("div", { style: { ...s.text, color: "var(--danger)", marginTop: 4 }, children: last.message }) : null,
		r.failures ? jsx("div", { style: { ...s.muted, marginTop: 2 }, children: `${r.failures} failed run(s) in a row` }) : null,
	] });
}

// ---------------------------------------------------------------- conflicts
function Diff({ spans }) {
	return jsx("div", { style: s.diff, children: spans.map((sp, i) => jsx("span", {
		style: sp.op === "added" ? s.added : sp.op === "removed" ? s.removed : undefined,
		children: (i ? " " : "") + sp.text,
	}, i)) });
}

function newerSide(c) {
	const mine = fromUtcText(c.mine_at), theirs = fromUtcText(c.theirs_at);
	if (!mine || !theirs || mine.getTime() === theirs.getTime()) return "";
	return mine > theirs ? "mine" : "theirs";
}

function chosenText(c) {
	return { local: "Keep mine", peer: `Keep ${c.peer}'s`, both: "Keep both" }[c.decision] || c.decision;
}

function Conflicts({ api, remote, onDone, setError }) {
	const [items, setItems] = useState(null);
	const [open, setOpen] = useState({});
	const load = useCallback(() => api.get("/conflicts", { remote }).then((d) => setItems(d.conflicts)).catch((e) => { setItems([]); if (e.status !== 409) setError(errorText(e)); }), [remote]);
	useEffect(() => { load(); }, [load]);
	const sel = useSelection(items ? items.map((c) => c.ident) : []);
	const choose = (ident, choice) => api.post("/conflicts/resolve", { remote, ident, choice }).then(() => { setOpen({ ...open, [ident]: false }); load(); onDone(); }).catch((e) => { setError(errorText(e)); throw e; });
	const byIdent = Object.fromEntries((items || []).map((c) => [c.ident, c]));
	// choice: "mine", "theirs", or "newer" (each item's newer side; items with no newer side are left alone)
	const bulk = (idents, choice) => eachInTurn(idents, (ident) => {
		const pick = choice === "newer" ? newerSide(byIdent[ident]) : choice;
		return pick ? api.post("/conflicts/resolve", { remote, ident, choice: pick }) : Promise.resolve();
	}).then(() => { sel.clear(); setOpen({}); load(); onDone(); }).catch((e) => { setError(errorText(e)); load(); throw e; });
	if (items === null) return jsx(Empty, { children: "Loading…" });
	if (!items.length) return jsx(Empty, { children: "No conflicts." });
	const peer = items[0].peer;
	return jsxs(Fragment, { children: [
		jsx(BulkBar, { sel, total: items.length, actions: (idents) => [
			jsx(Btn, { primary: true, onClick: () => bulk(idents, "newer"), children: `Keep the newer side (${idents.length})` }),
			jsx(Btn, { onClick: () => bulk(idents, "mine"), children: `Keep mine (${idents.length})` }),
			jsx(Btn, { onClick: () => bulk(idents, "theirs"), children: `Keep ${peer}'s (${idents.length})` }),
		] }),
		jsx("div", { style: s.list, children: items.map((c) => {
		const newer = newerSide(c);
		const mineAt = friendlyTime(fromUtcText(c.mine_at)), theirsAt = friendlyTime(fromUtcText(c.theirs_at));
		const isOpen = open[c.ident] !== undefined ? open[c.ident] : !c.decision;
		const line = c.decision
			? jsx("span", { style: { color: "var(--ok)" }, children: `${chosenText(c)} — applies at the next sync.` })
			: `Changed on both sides. This machine ${mineAt}, ${c.peer} ${theirsAt}.${newer ? (newer === "mine" ? " This machine's is newer." : ` ${c.peer}'s is newer.`) : ""}`;
		const toggle = jsx(Btn, { onClick: () => setOpen({ ...open, [c.ident]: !isOpen }), children: isOpen ? "Hide" : (c.decision ? "Change" : "Show") });
		return jsx(ItemRow, { ident: c.ident, sel, line, actions: toggle, children: isOpen ? jsxs("div", { children: [
			jsx("div", { style: { ...s.muted, marginTop: 6 }, children: `Struck-out red words are only in this machine's version. Green words are only in ${c.peer}'s.` }),
			jsx(Diff, { spans: c.diff }),
			jsxs("div", { style: s.row, children: [
				jsx(Btn, { primary: newer !== "theirs", onClick: () => choose(c.ident, "mine"), children: "Keep mine" }),
				jsx(Btn, { primary: newer === "theirs", onClick: () => choose(c.ident, "theirs"), children: `Keep ${c.peer}'s` }),
				c.can_keep_both ? jsx(Btn, { onClick: () => choose(c.ident, "both"), children: "Keep both" }) : null,
				jsx(Btn, { onClick: () => choose(c.ident, "skip"), children: "Skip" }),
			] }),
		] }) : null }, c.ident);
		}) }),
	] });
}

// ---------------------------------------------------------------- deletes
function Deletes({ api, onDone, setError }) {
	const [items, setItems] = useState(null);
	const load = useCallback(() => api.get("/deletes").then((d) => setItems(d.deletes)).catch((e) => { setItems([]); setError(errorText(e)); }), []);
	useEffect(() => { load(); }, [load]);
	const decide = (ident, decision) => api.post("/deletes/decide", { ident, decision }).then(() => { load(); onDone(); }).catch((e) => { setError(errorText(e)); throw e; });
	// The tab lists only what needs you. Deletes you already said yes to are one line.
	const waitingRows = (items || []).filter((d) => d.state === "waiting");
	const onTheirWay = (items || []).filter((d) => d.state === "confirmed").length;
	const waiting = waitingRows.map((d) => d.ident);
	const sel = useSelection(waiting);
	const bulk = (idents, decision) => eachInTurn(idents, (ident) => api.post("/deletes/decide", { ident, decision }))
		.then(() => { sel.clear(); load(); onDone(); }).catch((e) => { setError(errorText(e)); load(); throw e; });
	if (items === null) return jsx(Empty, { children: "Loading…" });
	const note = onTheirWay ? jsx("div", { style: { ...s.muted, padding: "8px 2px" }, children:
		`${onTheirWay} delete${onTheirWay === 1 ? "" : "s"} you said yes to will be carried out at the next sync.` }) : null;
	if (!waitingRows.length) return jsxs(Fragment, { children: [jsx(Empty, { children: "No deletes waiting for you." }), note] });
	return jsxs(Fragment, { children: [
		jsx(BulkBar, { sel, total: waiting.length, actions: (idents) => [
			jsx(Btn, { primary: true, onClick: () => bulk(idents, "confirm"), children: `Delete everywhere (${idents.length})` }),
			jsx(Btn, { onClick: () => bulk(idents, "decline"), children: `Keep them (${idents.length})` }),
		] }),
		jsx("div", { style: s.list, children: waitingRows.map((d) => jsx(ItemRow, {
			ident: d.ident,
			sel,
			line: "Deleted on one machine. The others keep it until you say yes.",
			actions: jsxs(Fragment, { children: [
				jsx(Btn, { primary: true, onClick: () => decide(d.ident, "confirm"), children: "Delete everywhere" }),
				jsx(Btn, { onClick: () => decide(d.ident, "decline"), children: "Keep it" }),
			] }),
		}, d.ident)) }),
		note,
	] });
}

// ---------------------------------------------------------------- held back
function Held({ api, remote, onDone, setError }) {
	const [items, setItems] = useState(null);
	const load = useCallback(() => api.get("/held", { remote }).then((d) => setItems(d.held)).catch((e) => { setItems([]); if (e.status !== 409) setError(errorText(e)); }), [remote]);
	useEffect(() => { load(); }, [load]);
	const decide = (ident, decision) => api.post("/held/decide", { remote, ident, decision }).then(() => { load(); onDone(); }).catch((e) => { setError(errorText(e)); throw e; });
	const sel = useSelection(items ? items.map((h) => h.ident) : []);
	const withText = new Set((items || []).filter((h) => h.incoming).map((h) => h.ident));
	const bulk = (idents, decision) => eachInTurn(idents, (ident) => api.post("/held/decide", { remote, ident, decision }))
		.then(() => { sel.clear(); load(); onDone(); }).catch((e) => { setError(errorText(e)); load(); throw e; });
	if (items === null) return jsx(Empty, { children: "Loading…" });
	if (!items.length) return jsx(Empty, { children: "Nothing held back." });
	return jsxs(Fragment, { children: [
		jsx("div", { style: { ...s.muted, margin: "0 0 6px" }, children: "Kiro Crew keeps these deleted on one machine, so it did not take the other machine's copy. Delete everywhere also removes the other machine's copy at the next sync." }),
		jsx(BulkBar, { sel, total: items.length, actions: (idents) => {
			const restorable = idents.filter((i) => withText.has(i));
			return [
				jsx(Btn, { onClick: () => bulk(idents, "delete_everywhere"), children: `Delete everywhere (${idents.length})` }),
				jsx(Btn, { onClick: () => bulk(idents, "keep"), children: `Keep deleted here (${idents.length})` }),
				jsx(Btn, { primary: true, disabled: !restorable.length, onClick: () => bulk(restorable, "restore"), children: `Restore (${restorable.length})` }),
			];
		} }),
		jsx("div", { style: s.list, children: items.map((h) => jsx(ItemRow, {
			ident: h.ident,
			sel,
			line: `Deleted on ${h.where === "here" ? "this machine" : "the Remote"}${h.proposal ? ` · review proposal ${h.proposal}` : ""}`,
			actions: jsxs(Fragment, { children: [
				jsx(Btn, { onClick: () => decide(h.ident, "delete_everywhere"), children: "Delete everywhere" }),
				jsx(Btn, { onClick: () => decide(h.ident, "keep"), children: "Keep deleted here" }),
				jsx(Btn, { primary: !!h.incoming, disabled: !h.incoming, onClick: () => decide(h.ident, "restore"), children: "Restore" }),
			] }),
			children: jsx("div", { style: { ...s.text, marginTop: 4 }, children: h.incoming || jsx("span", { style: s.muted, children: "The other machine's text arrives at the next sync." }) }),
		}, h.ident)) }),
	] });
}

// ---------------------------------------------------------------- saved documents
// Knowledge documents Memory Sync saved before replacing or deleting them. The tab exists
// only while there are some; `items` comes from the page so the tab count and list agree.
function Archives({ api, items, reload, setError }) {
	const sel = useSelection(items.map((a) => a.name));
	const restore = (name) => api.post("/kb-archives/restore", { name }).then(() => { reload(); }).catch((e) => { setError(errorText(e)); reload(); throw e; });
	const bulk = (names) => eachInTurn(names, (name) => api.post("/kb-archives/restore", { name }))
		.then(() => { sel.clear(); reload(); }).catch((e) => { setError(errorText(e)); reload(); throw e; });
	return jsxs(Fragment, { children: [
		jsx("div", { style: { ...s.muted, margin: "0 0 6px" }, children: "Memory Sync saved these Knowledge documents before it replaced or deleted them. Restore puts a document back in the library. A document is not restored if the library holds a different version of it." }),
		jsx(BulkBar, { sel, total: items.length, actions: (names) => [
			jsx(Btn, { primary: true, working: "Restoring…", onClick: () => bulk(names), children: `Restore selected (${names.length})` }),
		] }),
		jsx("div", { style: s.list, children: items.map((a) => jsx(ItemRow, {
			ident: a.ident,
			sel,
			selKey: a.name,
			label: a.title || splitIdent(a.ident).key,
			line: `Saved ${friendlyTime(fromEpoch(a.saved))} · ${a.chunks} part${a.chunks === 1 ? "" : "s"}`,
			actions: jsx(Btn, { primary: true, working: "Restoring…", onClick: () => restore(a.name), children: "Restore" }),
		}, a.name)) }),
	] });
}

// ---------------------------------------------------------------- setup
function Setup({ api, status, onDone, setError }) {
	const [all, setAll] = useState([]);
	const [picked, setPicked] = useState(new Set(status.remotes.map((r) => r.id)));
	const [interval, setInterval_] = useState(String(status.interval_min));
	const [ident, setIdent] = useState("");
	useEffect(() => { api.get("/remotes").then((d) => setAll(d.remotes)).catch((e) => setError(errorText(e))); }, []);
	const toggle = (id) => { const n = new Set(picked); n.has(id) ? n.delete(id) : n.add(id); setPicked(n); };
	const save = () => api.put("/settings", { remotes: [...picked], interval_min: parseInt(interval, 10) }).then(onDone).catch((e) => { setError(errorText(e)); throw e; });
	const del = () => api.post("/deletes", { ident }).then(() => { setIdent(""); onDone(); }).catch((e) => { setError(errorText(e)); throw e; });
	return jsxs("div", { children: [
		jsx("h3", { style: s.h3, children: "Remotes and schedule" }),
		jsx("div", { style: s.muted, children: "Remotes come from Settings → Remote Crew. Each one needs this plugin installed too." }),
		all.length ? all.map((r) => jsxs("label", { style: { ...s.row, margin: "4px 0" }, children: [
			jsx("input", { type: "checkbox", checked: picked.has(r.id), onChange: () => toggle(r.id) }),
			r.name, jsx("span", { style: s.muted, children: r.tunnel === "connected" ? "reachable" : `tunnel ${r.tunnel}` }),
		] }, r.id)) : jsx("div", { style: s.muted, children: "No Remotes are registered in Remote Crew on this machine." }),
		jsxs("div", { style: { ...s.row, marginTop: 6 }, children: [
			"Sync every",
			jsx("input", { value: interval, onChange: (e) => setInterval_(e.target.value), style: { ...s.input, width: 60 } }),
			jsx("span", { style: s.muted, children: "minutes (5 to 10080)" }),
			jsx(Btn, { primary: true, onClick: save, children: "Save" }),
		] }),
		jsx("h3", { style: s.h3, children: "Delete an item" }),
		jsx("div", { style: s.muted, children: "Deletes it on this machine now. The Remotes delete it after you say yes under Deletes." }),
		jsxs("div", { style: { ...s.row, marginTop: 6 }, children: [
			jsx("input", { value: ident, placeholder: "facts:pref.example", onChange: (e) => setIdent(e.target.value), style: { ...s.input, width: 320, fontFamily: "var(--mono)" } }),
			jsx(Btn, { disabled: !ident, onClick: del, children: "Delete here" }),
		] }),
	] });
}

// ---------------------------------------------------------------- activity
const ACTION = {
	got_new: "Added here", got_update: "Updated here", sent_new: "Added on the Remote", sent_update: "Updated on the Remote",
	deleted_here: "Deleted here", deleted_there: "Deleted on the Remote", held: "Held back", refused: "Refused",
};
const KIND_PLURAL = { facts: "facts", lessons: "lessons", episodes: "episodes", md: "files", kb: "documents" };

function listKinds(byKind) {
	return Object.entries(byKind).map(([k, n]) => `${n} ${n === 1 ? (KIND[k] || k) : (KIND_PLURAL[k] || k)}`).join(", ");
}

// One sentence for a finished run, from its counts: what came in, what went out, what waits.
function runSummary(h) {
	if (h.status !== "ok") return "";
	const got = {}, sent = {};
	const conflicts = h.conflicts_pending || 0;

	for (const [k, c] of Object.entries(h.counts || {})) {
		const g = (c.pulled_new || 0) + (c.pulled_updated || 0), p = (c.pushed_new || 0) + (c.pushed_updated || 0);
		if (g) got[k] = g;
		if (p) sent[k] = p;
	}
	const parts = [];
	if (Object.keys(got).length) parts.push(`Got ${listKinds(got)} from the Remote`);
	if (Object.keys(sent).length) parts.push(`sent ${listKinds(sent)}`);
	const deleted = h.deleted || 0;
	if (deleted) parts.push(`deleted ${deleted}`);
	if (conflicts) parts.push(`${conflicts} ${conflicts === 1 ? "conflict needs" : "conflicts need"} you`);
	if (h.held_back) parts.push(`${h.held_back} held back`);
	if (!parts.length) return h.in_sync ? "Already in sync. Nothing changed." : "Nothing changed.";
	const text = parts.join(", ");
	return text.charAt(0).toUpperCase() + text.slice(1) + ".";
}

function RunChanges({ changes, more }) {
	return jsxs("div", { style: { marginTop: 6 }, children: [
		changes.map(([ident, action], i) => {
			const { kind, key, store } = splitIdent(ident);
			return jsxs("div", { style: { ...s.row, fontSize: 13 }, children: [
				jsx("span", { style: { width: 170, color: action === "refused" ? "var(--danger)" : undefined }, children: ACTION[action] || action }),
				jsx("span", { style: s.muted, children: kind }),
				jsx("span", { style: { fontFamily: "var(--mono)", ...s.text }, children: store ? `${key} (${store})` : key }),
			] }, i);
		}),
		more ? jsx("div", { style: s.muted, children: `…and ${more} more.` }) : null,
	] });
}

function Activity({ history }) {
	if (!history.length) return jsx(Empty, { children: "No syncs yet." });
	return jsx("div", { style: s.list, children: history.map((h, i) => {
		const summary = runSummary(h);
		const changes = h.changes || [];
		return jsxs("div", { style: s.item, children: [
			jsxs("div", { style: s.row, children: [
				jsx("span", { style: { width: 130 }, children: friendlyTime(fromLog(h.time)) }),
				jsx("span", { style: { fontWeight: 600 }, children: h.remote }),
				jsx("span", { style: { color: h.status === "ok" ? "var(--ok)" : "var(--danger)" }, children: STATUS[h.status] || h.status }),
				jsx("span", { style: s.muted, children: TRIGGER[h.trigger] || h.trigger }),
			] }),
			summary ? jsx("div", { style: { marginTop: 4 }, children: summary }) : null,
			h.message ? jsx("div", { style: { ...s.muted, ...s.text, marginTop: 4 }, children: h.message }) : null,
			changes.length ? jsxs("details", { style: { marginTop: 4 }, children: [
				jsx("summary", { style: s.muted, children: (changes.length + (h.changes_more || 0)) === 1 ? "Show the item" : `Show the ${changes.length + (h.changes_more || 0)} items` }),
				jsx(RunChanges, { changes, more: h.changes_more || 0 }),
			] }) : null,
		] }, i);
	}) });
}

// ---------------------------------------------------------------- page
export default function MemorySyncPage() {
	const api = useMsApi();
	const [status, setStatus] = useState(null);
	const [error, setError] = useState("");
	const [tab, setTab] = useState("conflicts");
	const [remote, setRemote] = useState("");
	const [running, setRunning] = useState(false);
	const load = useCallback(() => api.get("/status").then((d) => { setStatus(d); setRemote((r) => r || (d.remotes[0] ? d.remotes[0].id : "")); }).catch((e) => setError(errorText(e))), []);
	const [archives, setArchives] = useState([]);
	// A machine with no Knowledge Library answers 409; that just means no saved documents.
	const loadArchives = useCallback(() => api.get("/kb-archives").then((d) => setArchives(d.archives || [])).catch(() => setArchives([])), []);
	useEffect(() => { load(); loadArchives(); const t = setInterval(() => { load(); loadArchives(); }, 10000); return () => clearInterval(t); }, [load, loadArchives]);
	// confirm: the owner's yes to a large first sync. A refusal that only waits for that
	// yes is shown on the Remote's bar, not as an error.
	const run = (id, confirm) => { setRunning(true); setError(""); return api.post("/run", { remote: id, confirm_large: !!confirm }).then((r) => { if (r.status !== "ok" && r.message && !r.needs_confirm) { setError(r.message); throw new Error(r.message); } }).catch((e) => { setError(errorText(e)); throw e; }).finally(() => { setRunning(false); load(); }); };
	const pause = () => api.put("/settings", { paused: !status.paused }).then(load).catch((e) => { setError(errorText(e)); throw e; });
	if (!status) return jsx("div", { style: s.page, children: error ? jsx("div", { style: s.banner("danger"), children: error }) : "Loading…" });
	const busy = running || status.running;
	const shown = status.remotes.find((r) => r.id === remote);
	const counts = { conflicts: shown ? shown.conflicts : 0, deletes: status.waiting_deletes, held: shown ? shown.held : 0 };
	const counts2 = { ...counts, saved: archives.length };
	const tabs = [["conflicts", "Conflicts"], ["deletes", "Deletes"], ["held", "Held back"], ...(archives.length ? [["saved", "Saved documents"]] : [])];
	const tabNow = tab === "saved" && !archives.length ? "conflicts" : tab;
	// Roles: a hub syncs to the Remotes it chose; a spoke is synced into by a hub. One
	// machine can be both (a chain), never both with the same other machine.
	const syncedBy = status.synced_by || [];
	const isHub = status.remotes.length > 0;
	const isSpoke = syncedBy.length > 0;
	const hubNames = syncedBy.map((h) => h.name || "another machine").join(", ");
	const subtitle = isHub ? (status.paused ? "Scheduled syncs are paused." : `Syncs every ${status.interval_min} minutes.`)
		: isSpoke ? "Another machine runs syncs here."
		: "Not linked yet. Pick Remotes under Setup, or install this on a hub.";
	return jsxs("div", { style: s.page, children: [
		jsxs("div", { style: s.spread, children: [
			jsxs("div", { children: [
				jsxs("div", { style: s.row, children: [
					jsx("h1", { style: s.h1, children: "Memory Sync" }),
					isHub ? jsx("span", { style: s.role, children: "Hub" }) : null,
					isSpoke ? jsx("span", { style: s.role, children: "Spoke" }) : null,
				] }),
				jsx("div", { style: s.muted, children: subtitle }),
			] }),
			isHub ? jsx(Btn, { onClick: pause, working: status.paused ? "Resuming…" : "Pausing…", children: status.paused ? "Resume" : "Pause" }) : null,
		] }),
		error ? jsx("div", { style: s.banner("danger"), children: error }) : null,
		jsx("h2", { style: s.h2, children: "Syncs to" }),
		isHub ? status.remotes.map((r) => jsx(RemoteBar, { r, paused: status.paused, onRun: run, busy }, r.id))
			: jsx(Empty, { children: isSpoke ? "None. Pick Remotes under Setup to make this a hub too." : "No Remote chosen yet. Choose one under Setup." }),
		jsx("h2", { style: s.h2, children: "Synced by" }),
		isSpoke ? syncedBy.map((h) => jsx("div", { style: s.bar, children: jsxs("div", { children: [
			jsx("span", { style: { fontWeight: 600 }, children: h.name || "Another machine" }),
			jsx("span", { style: s.muted, children: ` · Last sync ${friendlyTime(fromEpoch(h.last_sync))}` }),
		] }) }, h.gateway_id))
			: jsx(Empty, { children: "No other machine syncs into this one." }),
		isSpoke && !isHub ? jsx("div", { style: s.muted, children: `Conflicts and deletes are decided on ${hubNames}.` }) : null,
		jsx("h2", { style: s.h2, children: "Needs you" }),
		jsxs("div", { style: s.row, children: [
			...tabs.map(([id, label]) => jsx("button", { type: "button", style: s.tab(tabNow === id), onClick: () => setTab(id), children: `${label} ${counts2[id]}` }, id)),
			tabNow !== "deletes" && tabNow !== "saved" && status.remotes.length > 1 ? jsx("select", { value: remote, onChange: (e) => setRemote(e.target.value), style: s.input, children: status.remotes.map((r) => jsx("option", { value: r.id, children: r.name }, r.id)) }) : null,
		] }),
		jsx("div", { style: { marginTop: 8 }, children:
			tabNow === "deletes" ? jsx(Deletes, { api, onDone: load, setError })
			: tabNow === "saved" ? jsx(Archives, { api, items: archives, reload: loadArchives, setError })
			: !remote ? jsx(Empty, { children: "No Remote chosen." })
			: tabNow === "conflicts" ? jsx(Conflicts, { api, remote, onDone: load, setError })
			: jsx(Held, { api, remote, onDone: load, setError }),
		}),
		jsxs("details", { style: s.fold, children: [
			jsx("summary", { style: s.foldTitle, children: "Setup" }),
			jsx(Setup, { api, status, onDone: load, setError }),
		] }),
		jsxs("details", { style: s.fold, open: true, children: [
			jsx("summary", { style: s.foldTitle, children: "Activity" }),
			jsx("div", { style: { marginTop: 8 }, children: jsx(Activity, { history: status.history }) }),
		] }),
	] });
}
