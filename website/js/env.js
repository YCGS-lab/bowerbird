// Where the website gets its tiles, and what the user has unlocked.
//
//   - env.json: the URLs of the services the website calls: `api`, the tile
//     API every map tile comes from (terraform/tiler), and `places`, the place
//     search (terraform/places). On a local server only (localhost),
//     `?service.<name>=<url>` in the page URL sets one, for testing (e.g.
//     `?service.api=http://localhost:8100` with tiler/serve-local.sh).
//     Deployed sites ignore it: a link could otherwise send the user's
//     stored Planet key to any host.
//   - Credentials (API keys) the user enters in the Credentials dialog, kept
//     in this browser only: localStorage when "remember" is ticked, else
//     sessionStorage. Datasets that need one (product.requires.credential)
//     are locked until it is set.

export const env = { services: {} };

// #region load-env
export async function loadEnv(url = "env.json") {
  let cfg = {};
  try {
    const res = await fetch(url, { cache: "no-cache" });
    if (res.ok) cfg = await res.json();
  } catch {
    // no env.json: defaults
  }
  env.services = { ...(cfg.services ?? {}) };
  if (isLocalHost(location.hostname))
    for (const [k, v] of new URLSearchParams(location.search))
      if (k.startsWith("service.") && /^https?:\/\//.test(v)) env.services[k.slice(8)] = v;
  for (const [k, v] of Object.entries(env.services)) if (typeof v === "string") env.services[k] = v.replace(/\/$/, "");
  return env;
}
// #endregion load-env

/** Whether the page is served from this machine (where `?service.*` overrides apply). */
export function isLocalHost(host) {
  return ["localhost", "127.0.0.1", "[::1]", "::1"].includes(host) || host.endsWith(".localhost");
}

/** Credentials the website can use, by name (as in product.requires.credential). */
export const CREDENTIALS = {
  planet: {
    label: "Planet API key",
    dataset: "Planet monthly basemaps",
    help: "From your Planet account settings. Sent to Planet (the Basemaps API) and with Planet tile requests to the tile API, which sends them on to Planet.",
    link: "https://www.planet.com/account/#/user-settings",
  },
};

// #region credentials-store
const STORE_KEY = "newhaven-credentials";
const listeners = new Set();

function readStore(storage) {
  try {
    return JSON.parse(storage.getItem(STORE_KEY) || "{}");
  } catch {
    return {};
  }
}

/** The credential's value, or "" if not set. */
export function credential(name) {
  return readStore(sessionStorage)[name] || readStore(localStorage)[name] || "";
}

/** Whether the credential is remembered across browser sessions. */
export function remembered(name) {
  return !!readStore(localStorage)[name];
}

/** Set (or with "" clear) a credential; `remember` keeps it in localStorage. */
export function setCredential(name, value, remember) {
  for (const storage of [localStorage, sessionStorage]) {
    const all = readStore(storage);
    delete all[name];
    if (value && (storage === localStorage) === !!remember) all[name] = value;
    storage.setItem(STORE_KEY, JSON.stringify(all));
  }
  listeners.forEach((fn) => fn(name));
}

/** Call `fn(name)` whenever a credential changes. */
export function onCredentialsChange(fn) {
  listeners.add(fn);
}
// #endregion credentials-store

// #region requirement
/**
 * Whether a product can be shown here: {ok: true}, or {ok: false, kind:
 * "credential" | "cloud", credential, message} with a short reason for
 * tooltips and notices.
 */
export function requirement(product) {
  if (!env.services.api)
    return {
      ok: false,
      kind: "cloud",
      message: isLocalHost(location.hostname)
        ? "No tile API: env.json has no services.api (or add ?service.api=<url> to the page URL)."
        : "No tile API: env.json has no services.api.",
    };
  const r = product?.requires;
  if (r?.credential && !credential(r.credential)) {
    const c = CREDENTIALS[r.credential];
    return {
      ok: false,
      kind: "credential",
      credential: r.credential,
      message: `Requires a ${c?.label ?? r.credential}: add it under Credentials.`,
    };
  }
  return { ok: true };
}
// #endregion requirement

// --------------------------------------------------------------------------
// Credentials dialog
// --------------------------------------------------------------------------

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);

// #region credentials-dialog
/** Fill the <dialog id="credentials-dialog"> and wire the header button. */
export function initCredentialsDialog() {
  const dialog = document.getElementById("credentials-dialog");
  const button = document.getElementById("credentials-button");
  const form = dialog.querySelector("form");
  const render = () => {
    form.querySelector(".cred-fields").innerHTML = Object.entries(CREDENTIALS)
      .map(
        ([name, c]) => `
        <fieldset class="cred" data-name="${name}">
          <legend>${esc(c.label)} <span class="cred-for">for ${esc(c.dataset)}</span></legend>
          <div class="cred-row">
            <input type="password" name="${name}" autocomplete="off" spellcheck="false" value="${esc(credential(name))}"
              placeholder="Not set" aria-label="${esc(c.label)}" />
            <button type="button" class="btn subtle cred-show" title="Show / hide">Show</button>
            <button type="button" class="btn subtle cred-clear" title="Forget this key">Clear</button>
          </div>
          <label class="cred-remember"><input type="checkbox" name="${name}-remember" ${remembered(name) ? "checked" : ""} />
            Remember in this browser</label>
          <p class="cred-help">${esc(c.help)} <a href="${c.link}" target="_blank" rel="noopener">Get a key</a></p>
        </fieldset>`,
      )
      .join("");
    form.querySelectorAll(".cred").forEach((fs) => {
      const input = fs.querySelector("input[type=password], input[type=text]");
      fs.querySelector(".cred-show").addEventListener("click", () => (input.type = input.type === "password" ? "text" : "password"));
      fs.querySelector(".cred-clear").addEventListener("click", () => (input.value = ""));
    });
  };
  const update = () => {
    const n = Object.keys(CREDENTIALS).filter((k) => credential(k)).length;
    button.classList.toggle("has-keys", n > 0);
    button.title = n ? `${n} API key${n > 1 ? "s" : ""} set` : "Enter API keys for locked datasets";
  };
  button.addEventListener("click", () => openCredentials());
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    for (const name of Object.keys(CREDENTIALS)) {
      const value = form.elements[name].value.trim();
      const remember = form.elements[`${name}-remember`].checked;
      if (value !== credential(name) || remember !== remembered(name)) setCredential(name, value, remember);
    }
    dialog.close();
  });
  dialog.querySelector(".cred-cancel").addEventListener("click", () => dialog.close());
  // Focus goes back to whatever opened the dialog (a picker, a notice's button), else the Credentials button.
  let opener = null;
  dialog.addEventListener("close", () => (opener?.isConnected && !opener.closest("[hidden]") ? opener : button).focus());
  onCredentialsChange(update);
  update();
  openCredentials = (focus) => {
    opener = document.activeElement;
    render();
    dialog.showModal();
    (focus && form.elements[focus])?.focus();
  };
}
// #endregion credentials-dialog

/** Open the credentials dialog, focusing one credential's field. */
export let openCredentials = () => {};
