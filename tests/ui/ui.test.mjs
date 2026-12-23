import test from "node:test";
import assert from "node:assert/strict";
import { mount, HttpError } from "./harness.mjs";

const remote = (o = {}) => ({ id: "r1", name: "atlas", tunnel: "connected", last_ok: 1766400000, next_run: 1766403600,
	last_run: { status: "ok", time: "2026-12-22T12:32:27-0800", message: "" }, failures: 0, conflicts: 0, held: 0, ...o });
const status = (o = {}) => ({ remotes: [remote()], synced_by: [], waiting_deletes: 0, paused: false, running: false,
	interval_min: 60, history: [], ...o });
const conflict = (o = {}) => ({ ident: "facts:pref.a", peer: "atlas", mine_at: "2026-12-22 20:00 UTC", theirs_at: "2026-12-22 21:00 UTC",
	diff: [{ op: "same", text: "keep" }, { op: "removed", text: "old" }, { op: "added", text: "new" }], can_keep_both: true, decision: null, ...o });
const spoke = [{ gateway_id: "g", name: "mac", last_sync: 1766400000 }];

async function page(routes) {
	const m = mount({ "GET /status": () => status(), "GET /conflicts": () => ({ conflicts: [] }),
		"GET /held": () => ({ held: [] }), "GET /deletes": () => ({ deletes: [] }), "GET /remotes": () => ({ remotes: [] }), ...routes });
	await m.render();
	return m;
}

test("setup: unlinked machine shows the empty state; saving sends picked remotes and interval", async () => {
	let saved;
	const m = await page({
		"GET /status": () => status({ remotes: [] }),
		"GET /remotes": () => ({ remotes: [{ id: "r1", name: "atlas", tunnel: "connected" }] }),
		"PUT /settings": (q, b) => { saved = b; return {}; },
	});
	assert.match(m.text(), /Not linked yet/);
	assert.match(m.text(), /No Remote chosen yet/);
	const setup = m.host.querySelectorAll("details")[0];
	await m.click(setup.querySelector("input[type=checkbox]"));
	await m.type(setup.querySelector("input:not([type=checkbox])"), "30");
	await m.click(m.button("Save"));
	assert.deepEqual(saved, { remotes: ["r1"], interval_min: 30 });
	await m.unmount();
});

test("roles: hub, spoke, and both", async () => {
	let m = await page({});
	assert.match(m.text(), /Hub/);
	assert.match(m.text(), /Syncs every 60 minutes/);
	await m.unmount();
	m = await page({ "GET /status": () => status({ remotes: [], synced_by: spoke }) });
	assert.match(m.text(), /Spoke/);
	assert.doesNotMatch(m.text(), /Hub/);
	assert.match(m.text(), /Conflicts and deletes are decided on mac/);
	await m.unmount();
	m = await page({ "GET /status": () => status({ synced_by: spoke }) });
	assert.match(m.text(), /Hub/);
	assert.match(m.text(), /Spoke/);
	await m.unmount();
});

test("sync now posts the run for the remote", async () => {
	let runBody;
	const m = await page({ "POST /run": (q, b) => { runBody = b; return { status: "ok" }; } });
	await m.click(m.button("Sync now"));
	assert.deepEqual(runBody, { remote: "r1", confirm_large: false });
	await m.unmount();
});

test("large first sync: the bar offers Sync anyway, which confirms", async () => {
	const bodies = [];
	const m = await page({
		"GET /status": () => status({ remotes: [remote({ last_run: { status: "refused", time: "2026-12-22T12:00:00-0800",
			message: "500 items would change. Nothing was changed; confirm to go ahead.", needs_confirm: true } })] }),
		"POST /run": (q, b) => { bodies.push(b); return { status: "refused", message: "x", needs_confirm: true }; },
	});
	assert.match(m.text(), /Nothing was changed yet/);
	await m.click(m.button("Sync anyway"));
	assert.equal(bodies[0].confirm_large, true);
	await m.unmount();
});

test("errors: failed run shows the server message; unreachable remote disables Sync now; status failure shows a banner", async () => {
	let m = await page({ "POST /run": () => { throw new HttpError(500, { error: "peer exploded" }); } });
	await m.click(m.button("Sync now"));
	assert.match(m.text(), /peer exploded/);
	await m.unmount();
	m = await page({ "GET /status": () => status({ remotes: [remote({ tunnel: "down" })] }) });
	assert.match(m.text(), /Unreachable/);
	assert.equal(m.button("Sync now").disabled, true);
	await m.unmount();
	m = await page({ "GET /status": () => { throw new HttpError(503, {}); } });
	assert.match(m.text(), /The request failed \(503\)/);
	await m.unmount();
});

test("busy: a running sync disables the button and says so", async () => {
	const m = await page({ "GET /status": () => status({ running: true }) });
	assert.equal(m.button("A sync is running").disabled, true);
	await m.unmount();
});

test("conflicts: word diff renders; keep theirs posts the choice", async () => {
	let posted;
	const m = await page({
		"GET /status": () => status({ remotes: [remote({ conflicts: 1 })] }),
		"GET /conflicts": () => ({ conflicts: [conflict()] }),
		"POST /conflicts/resolve": (q, b) => { posted = b; return {}; },
	});
	assert.match(m.text(), /Conflicts 1/);
	assert.match(m.text(), /atlas's is newer/);
	const del = [...m.host.querySelectorAll("span")].find((e) => e.textContent.trim() === "old");
	assert.ok(del && del.style.textDecoration.includes("line-through"));
	await m.click(m.button("Keep atlas's"));
	assert.deepEqual(posted, { remote: "r1", ident: "facts:pref.a", choice: "theirs" });
	await m.unmount();
});

test("conflicts: bulk keep-the-newer-side resolves each row to its newer side", async () => {
	const posts = [];
	const m = await page({
		"GET /status": () => status({ remotes: [remote({ conflicts: 2 })] }),
		"GET /conflicts": () => ({ conflicts: [conflict(), conflict({ ident: "facts:pref.b", mine_at: "2026-12-22 22:00 UTC" })] }),
		"POST /conflicts/resolve": (q, b) => { posts.push(b); return {}; },
	});
	await m.click(m.host.querySelector("input[type=checkbox]"));
	await m.click(m.button("Keep the newer side"));
	assert.deepEqual(posts.map((p) => [p.ident, p.choice]), [["facts:pref.a", "theirs"], ["facts:pref.b", "mine"]]);
	await m.unmount();
});

test("deletes: waiting rows can be confirmed; confirmed ones are a one-line note", async () => {
	const decisions = [];
	const m = await page({
		"GET /status": () => status({ waiting_deletes: 1 }),
		"GET /deletes": () => ({ deletes: [{ ident: "facts:pref.gone", state: "waiting" }, { ident: "facts:pref.ok", state: "confirmed" }] }),
		"POST /deletes/decide": (q, b) => { decisions.push(b); return {}; },
	});
	await m.click(m.button("Deletes"));
	assert.match(m.text(), /pref\.gone/);
	assert.doesNotMatch(m.text(), /pref\.ok/);
	assert.match(m.text(), /1 delete you said yes to/);
	await m.click(m.button("Delete everywhere"));
	assert.deepEqual(decisions, [{ ident: "facts:pref.gone", decision: "confirm" }]);
	await m.unmount();
});

test("held back: restore is disabled until the other side's text has arrived", async () => {
	const decisions = [];
	const m = await page({
		"GET /status": () => status({ remotes: [remote({ held: 2 })] }),
		"GET /held": () => ({ held: [
			{ ident: "facts:pref.a", where: "here", incoming: "their text", proposal: "2244" },
			{ ident: "facts:pref.b", where: "remote", incoming: null }] }),
		"POST /held/decide": (q, b) => { decisions.push(b); return {}; },
	});
	await m.click(m.button("Held back"));
	const restores = [...m.host.querySelectorAll("button")].filter((b) => b.textContent.trim() === "Restore");
	assert.equal(restores.length, 2);
	assert.equal(restores[0].disabled, false);
	assert.equal(restores[1].disabled, true);
	assert.match(m.text(), /review proposal 2244/);
	await m.click(restores[0]);
	assert.deepEqual(decisions[0], { remote: "r1", ident: "facts:pref.a", decision: "restore" });
	await m.unmount();
});

test("setup: delete-an-item posts the ident; button is disabled while empty", async () => {
	let posted;
	const m = await page({ "POST /deletes": (q, b) => { posted = b; return {}; } });
	assert.equal(m.button("Delete here").disabled, true);
	await m.type(m.host.querySelector("input[placeholder='facts:pref.example']"), "facts:pref.zap");
	await m.click(m.button("Delete here"));
	assert.deepEqual(posted, { ident: "facts:pref.zap" });
	await m.unmount();
});

test("peer text is rendered as text, never HTML", async () => {
	const m = await page({
		"GET /status": () => status({ remotes: [remote({ conflicts: 1 })] }),
		"GET /conflicts": () => ({ conflicts: [conflict({ diff: [{ op: "added", text: "<img src=x onerror=alert(1)>" }] })] }),
	});
	assert.equal(m.host.querySelector("img"), null);
	assert.match(m.text(), /<img src=x/);
	await m.unmount();
});

test("pause toggles scheduled syncs", async () => {
	let body;
	const m = await page({ "PUT /settings": (q, b) => { body = b; return {}; } });
	await m.click(m.button("Pause"));
	assert.deepEqual(body, { paused: true });
	await m.unmount();
});

const archive = (o = {}) => ({ name: "a1.json", ident: "kb:doc-1", title: "Router notes", chunks: 3, saved: 1766400000, ...o });

test("saved documents: tab is hidden when there are none, and listed when there are", async () => {
	let m = await page({ "GET /kb-archives": () => ({ archives: [] }) });
	assert.equal(m.button("Saved documents"), undefined);
	await m.unmount();
	m = await page({ "GET /kb-archives": () => ({ archives: [archive(), archive({ name: "a2.json", ident: "kb:doc-2", title: "Wiring", chunks: 1 })] }) });
	assert.ok(m.button("Saved documents 2"));
	await m.click(m.button("Saved documents"));
	assert.match(m.text(), /Router notes/);
	assert.match(m.text(), /3 parts/);
	assert.match(m.text(), /1 part(?!s)/);
	await m.unmount();
});

test("saved documents: a machine without a Knowledge Library (409) shows no tab", async () => {
	const m = await page({ "GET /kb-archives": () => { throw new HttpError(409, { error: "this instance has no Knowledge Library" }); } });
	assert.equal(m.button("Saved documents"), undefined);
	assert.doesNotMatch(m.text(), /Knowledge Library/);
	await m.unmount();
});

test("saved documents: restore posts the file name and the list refreshes", async () => {
	let posted, restored = false;
	const m = await page({
		"GET /kb-archives": () => ({ archives: restored ? [] : [archive()] }),
		"POST /kb-archives/restore": (q, b) => { posted = b; restored = true; return { ok: true }; },
	});
	await m.click(m.button("Saved documents"));
	await m.click(m.button("Restore"));
	assert.deepEqual(posted, { name: "a1.json" });
	assert.equal(m.button("Saved documents"), undefined);
	assert.doesNotMatch(m.text(), /Router notes/);
	await m.unmount();
});

test("saved documents: busy and not-restored errors show in plain words and the row stays", async () => {
	let err = new HttpError(409, { error: "a sync is running; try again in a minute" });
	const m = await page({
		"GET /kb-archives": () => ({ archives: [archive()] }),
		"POST /kb-archives/restore": () => { throw err; },
	});
	await m.click(m.button("Saved documents"));
	await m.click(m.button("Restore"));
	assert.match(m.text(), /a sync is running; try again in a minute/);
	err = new HttpError(409, { error: "the library already holds a different version of this document" });
	await m.click(m.button("Restore"));
	assert.match(m.text(), /already holds a different version/);
	assert.match(m.text(), /Router notes/);
	await m.unmount();
});

test("saved documents: select several and Restore selected posts each in turn", async () => {
	const posts = [];
	const m = await page({
		"GET /kb-archives": () => ({ archives: [archive(), archive({ name: "a2.json", title: "Two" }), archive({ name: "a3.json", title: "Three" })] }),
		"POST /kb-archives/restore": (q, b) => { posts.push(b.name); return { ok: true }; },
	});
	await m.click(m.button("Saved documents"));
	await m.click(m.host.querySelector("input[aria-label='Select Router notes']"));
	await m.click(m.host.querySelector("input[aria-label='Select Three']"));
	assert.match(m.text(), /2 of 3 selected/);
	await m.click(m.button("Restore selected"));
	assert.deepEqual(posts, ["a1.json", "a3.json"]);
	await m.unmount();
});

test("saved documents: titles are rendered as text, never HTML", async () => {
	const m = await page({ "GET /kb-archives": () => ({ archives: [archive({ title: "<img src=x onerror=alert(1)>" })] }) });
	await m.click(m.button("Saved documents"));
	assert.equal(m.host.querySelector("img"), null);
	assert.match(m.text(), /<img src=x/);
	await m.unmount();
});

test("activity: a run says what it did, and its items can be opened", async () => {
	const run = { remote: "r1", status: "ok", trigger: "schedule", time: "2026-12-22T12:32:27-0800", in_sync: false, held_back: 1, conflicts_pending: 1, deleted: 2,
		counts: { facts: { pulled_new: 2, pushed_updated: 1, conflicts: 3 }, lessons: { pulled_updated: 1 } },
		changes: [["facts:pref.a", "got_new"], ["facts:pref.b", "sent_update"], ["lessons:x<script>", "got_update"]], changes_more: 2 };
	const idle = { remote: "r1", status: "ok", trigger: "schedule", time: "2026-12-22T11:32:27-0800", in_sync: true, counts: {}, changes: [] };
	const m = await page({ "GET /status": () => status({ history: [run, idle] }) });
	assert.match(m.text(), /Got 2 facts, 1 lesson from the Remote, sent 1 fact, deleted 2, 1 conflict needs you, 1 held back\./);
	assert.match(m.text(), /Already in sync\. Nothing changed\./);
	assert.match(m.text(), /Show the 5 items/);
	assert.match(m.text(), /Added here\s*fact\s*pref\.a/);
	assert.match(m.text(), /Updated on the Remote\s*fact\s*pref\.b/);
	assert.match(m.text(), /…and 2 more\./);
	assert.equal(m.host.querySelector("script"), null);
	await m.unmount();
});

test("activity: a resolved conflict is not reported as waiting, and one item reads singular", async () => {
	const run = { remote: "r1", status: "ok", trigger: "manual", time: "2026-12-22T12:32:27-0800", in_sync: true, held_back: 0,
		conflicts_pending: 0, counts: { facts: { pulled_new: 1, conflicts: 1 } }, changes: [["facts:pref.a", "got_new"]], changes_more: 0 };
	const m = await page({ "GET /status": () => status({ history: [run] }) });
	assert.match(m.text(), /Got 1 fact from the Remote\./);
	assert.doesNotMatch(m.text(), /needs you|need you/);
	assert.match(m.text(), /Show the item/);
	await m.unmount();
});
