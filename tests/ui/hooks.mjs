// Resolve the page's imports the way the host does: the App Kit becomes a stub that
// reads the fake API, and React comes from this folder's node_modules.
const HERE = new URL("./harness.mjs", import.meta.url).href;
const SDK = new URL("./sdk-stub.mjs", import.meta.url).href;

export async function resolve(specifier, context, next) {
	if (specifier === "@kirocrew/app-sdk") return { url: SDK, shortCircuit: true };
	if (/^react(\/|$)/.test(specifier)) return next(specifier, { ...context, parentURL: HERE });
	return next(specifier, context);
}
