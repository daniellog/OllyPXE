const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('node:fs').readFileSync(0, 'utf8');
const script = require('node:fs').readFileSync(require('node:path').join(__dirname, '..', 'ollypxe', 'web', 'static', 'app.js'), 'utf8');
assert.match(html, /<script src=\/ui\/app\.js><\/script>/);
assert(!/\son(click|submit|input|change)=/.test(html), 'inline event handlers are blocked by the CSP');
assert.match(html, /<table class="boot-method"><caption>Boot method and detection evidence<\/caption>/);
assert.match(html, /<th scope="row">Boot validation<\/th>/);
assert.match(html, /&lt;script&gt;bad&lt;\/script&gt;/);
assert.equal((html.match(/<th scope="row">Evidence<\/th>/g) || []).length, 1);
assert.match(html, /detection cue/);
assert.match(html, /<details class=evidence><summary>Raw evidence<\/summary><pre>&lt;script&gt;bad&lt;\/script&gt;<\/pre><\/details>/);
assert(!html.includes('Imported ISOs'));
const decode = v => v.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&amp;/g, '&');
const argLists = [...html.matchAll(/data-args=(?:'([^']*)'|"([^"]*)")/g)].map(m => decode(m[1] ?? m[2]));
assert(argLists.length > 0);
for (const raw of argLists) assert(Array.isArray(JSON.parse(raw)), 'data-args must be a JSON array: ' + raw);
const sharedStore = new Map();
const sessionStorage = {
    getItem(k) { return sharedStore.has(k) ? sharedStore.get(k) : null; },
    setItem(k, v) { sharedStore.set(k, String(v)); },
    removeItem(k) { sharedStore.delete(k); },
    clear() { sharedStore.clear(); }
};
function setup(hash) {
    const elements = {};
    function element(id) {
        return {id, textContent: '', dataset: {}, attrs: {}, files: [],
            classList: {active: false, toggle(name, value) {this[name] = value;}},
            setAttribute(k, v) {this.attrs[k] = v;}, removeAttribute(k) {delete this.attrs[k];}, addEventListener() {}};
    }
    for (const m of html.matchAll(/\bid=([\w-]+)/g)) elements[m[1]] = element(m[1]);
    const pages = [...html.matchAll(/<section id=(\w+) class="page/g)].map(m => elements[m[1]]);
    const buttons = [...html.matchAll(/<button data-page=(\w+)/g)].map(m => Object.assign(element(''), {dataset: {page: m[1]}}));
    const logs = [element(''), element('')], listeners = {}, timers = new Map(), requested = [];
    let timer = 0, reloads = 0, response = {ok: true, json: async () => ({tasks: {}, server: {service: 'active', isos: 2, library_size: 3 * 1024 ** 3, profiles: 1, uptime: 7200, logs: 'ok'}})};
    const entries = [hash]; let index = 0;
    const location = {get hash() {return entries[index];}, set hash(v) {entries.splice(++index); entries[index] = '#' + v.replace(/^#/, '');}, reload() {reloads++;}};
    const history = {replaceState(a, b, v) {entries[index] = v;}, back() {if(index) index--; listeners.hashchange();}, forward() {if(index < entries.length - 1) index++; listeners.hashchange();}};
    const context = vm.createContext({document: {addEventListener: (n, f) => listeners['document:' + n] = f, getElementById: id => elements[id], querySelectorAll: s => s === '.page' ? pages : s === 'nav button' ? buttons : s === '.activityLog' ? logs : []}, location, history,
        window: {addEventListener: (n, f) => listeners[n] = f, sessionStorage}, AbortSignal, confirm: () => true, prompt: () => null,
        sessionStorage,
        status: '', upload: elements.upload,
        fetch: async (url) => {requested.push(String(url)); if(response instanceof Error) throw response; return response;},
        setTimeout: (f, delay) => {timers.set(++timer, {f, delay}); return timer;}, clearTimeout: id => timers.delete(id),
        XMLHttpRequest: function() {context.xhr = this; this.upload = {}; this.open = () => {}; this.send = () => {};}});
    context.librarySize = elements.librarySize;
    vm.runInContext(script, context);
    return {context, listeners, elements, pages, buttons, history, location, timers, sessionStorage, requested, response(v) {response = v;}, get reloads() {return reloads;}};
}
const flush = () => new Promise(resolve => setImmediate(resolve));
(async () => {
    for (const page of ['status', 'library', 'boots', 'upload', 'users', 'account']) {
        const app = setup('#' + page); await flush();
        assert.deepEqual(app.pages.filter(p => p.classList.active).map(p => p.id), [page]);
        assert.equal(app.buttons.find(b => b.classList.active).dataset.page, page);
        assert.equal(app.buttons.find(b => b.classList.active).attrs['aria-current'], 'page');
    }
    // Pages that show server data must load it when they are opened (a page whose loader is never called is blank).
    for (const [page, url] of [['network', '/api/diagnostics'], ['boottests', '/api/boot-tests'], ['boots', '/api/boots']]) {
        const app = setup('#' + page); await flush();
        assert(app.requested.some(u => u.startsWith(url)), `opening #${page} must request ${url}; requested: ${app.requested}`);
    }
    const delegated = setup('#status'); await flush();
    const clicked = {dataset: {click: 'showPage', args: '["upload"]'}};
    delegated.listeners['document:click']({target: {closest: () => clicked}});
    assert(delegated.elements.upload.classList.active);
    delegated.listeners['document:click']({target: {closest: () => ({dataset: {click: 'constructor'}})}});
    for (const hash of ['', '#missing', '#__proto__', '#%broken']) {
        const app = setup(hash); await flush(); assert.equal(app.location.hash, '#status'); assert(app.elements.status.classList.active);
    }
    const app = setup('#library'); await flush();
    app.context.showPage('upload');
    app.history.back(); assert(app.elements.library.classList.active);
    app.history.forward(); assert(app.elements.upload.classList.active);
    assert(setup(app.location.hash).elements.upload.classList.active);
    assert.equal(app.buttons[0].dataset.page, 'status');
    assert(html.includes(">Status</button>"));
    assert(html.includes(">Boot activity</button>"));
    assert(html.includes('id=bootEventsRows'));
    assert(html.includes('id=kernelLogRows'));
    assert(html.includes(">Users</button>"));
    assert(html.includes('id=userRows'));
    assert(html.includes('id=accountName'));
    assert(html.includes('id=currentPassword'));
    assert(html.includes('id=ownNewPassword'));
    assert(html.includes("data-page=account"));
    assert(script.includes("/api/account/password"));
    assert(html.includes('id=newRole'));
    assert(html.includes('Read-only user'));
    assert(html.includes('id=playButton'));
    assert(html.includes('id=librarySize'));
    assert(html.includes('id=catalogFilter'));
    assert(script.includes('function filterCatalog'));
    assert.match(script, /librarySize\.textContent=.*GiB/);
    assert.equal(app.elements.librarySize.textContent, '3.00 GiB');
    app.response({ok: true, json: async () => ({tasks: {}, server: {service: 'active', isos: 0, library_size: -1, profiles: 0, uptime: 0}})});
    await app.context.pollStatus(); assert.equal(app.elements.librarySize.textContent, '–');
    assert(html.includes('aria-label="Restart service"'));
    assert(html.includes('aria-label="Stop service"'));
    assert(html.includes('class=service-actions'));
    const usersPage = setup('#users'); await flush();
    assert(usersPage.elements.users.classList.active);
    assert(html.indexOf('id=message') < html.indexOf('<section'));
    assert.equal(app.context.status, '');
    app.response(new Error('offline')); await app.context.pollStatus();
    assert.equal(app.elements.serviceState.textContent, 'Unavailable');
    assert.match(app.elements.serverLog.textContent, /offline/); assert.equal(app.timers.size, 1);
    await app.context.run('scan', 'test.iso'); assert.match(app.elements.message.textContent, /offline/);
    await app.context.service('restart'); assert.match(app.elements.message.textContent, /offline/);
    app.response({ok: false, status: 503, text: async () => 'Service unavailable'});
    await app.context.pollStatus(); assert.match(app.elements.serverLog.textContent, /503/);
    app.response({ok: true, json: async () => {throw new Error('Bad JSON');}});
    await app.context.pollStatus(); assert.match(app.elements.serverLog.textContent, /Bad JSON/);
    app.context.uploadIso(); assert.equal(app.elements.message.textContent, 'Choose an ISO');
    app.elements.file.files = [{name: 'test.iso'}]; app.context.uploadIso(); assert(app.elements.uploadButton.disabled);
    app.response({ok: true, json: async () => ({tasks: {iso: {state: 'working'}}, server: {service: 'active', uptime: 0}})});
    await app.context.pollStatus();
    app.response({ok: true, json: async () => ({tasks: {}, server: {service: 'active', uptime: 0}})});
    await app.context.pollStatus(); assert.equal(app.reloads, 0);
    app.context.xhr.onerror(); assert.equal(app.elements.uploadButton.disabled, false);
    await app.context.pollStatus(); assert.equal(app.reloads, 1); assert.equal(app.location.hash, '#upload');
    app.context.uploadIso(); app.context.xhr.status = 201; app.context.xhr.responseText = '{"ok":true}'; app.context.xhr.onload();
    assert.equal(app.reloads, 2); assert.equal(app.location.hash, '#upload');
    assert.equal(app.timers.size, 1);
    assert.equal(app.elements.message.className, 'success');
    assert.equal(app.sessionStorage.getItem('olly_msg'), JSON.stringify({msg: '{"ok":true}', isErr: false}));
    const freshApp = setup('#status'); await flush();
    assert.equal(freshApp.elements.message.textContent, '{"ok":true}');
    assert.equal(freshApp.elements.message.className, 'success');
    console.log('Rendered navigation, history, errors, polling and upload checks passed');
})().catch(error => {console.error(error); process.exitCode = 1;});
