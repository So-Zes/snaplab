(() => {
  const $ = id => document.getElementById(id);
  let lang = window.snapBrowserLang();
  const adding = location.hash === '#add';
  let catalog = [];
  let apps = [];          // AI apps on this PC (filled by loadApps)
  let endpointVersion = 0;
  function clearEndpointKey() {
    endpointVersion++;
    $('api-key').value = '';
    catalog = [];
    $('model-list').hidden = true;
  }
  $('base-url').addEventListener('input', clearEndpointKey);
  const labels = {'setup-title':'title', 'setup-help':'help', 'provider-label':'provider', 'url-label':'url',
    'model-label':'model', 'key-label':'key', 'setup-privacy':'privacy', 'test-provider':'continue', 'snapscribe-hint':'snapscribe',
    'edit-url':'editurl'};
  const t = (key, vars) => window.snapT(lang, key, vars);
  $('setup-language').replaceChildren(...window.snapLangs().map(item => {
    const option = document.createElement('option'); option.value = item.code; option.textContent = item.name; return option;
  }));
  function translate() {
    document.documentElement.lang = lang; document.title = t('setup.title') + ' · SnapLab';
    for (const [id,key] of Object.entries(labels)) $(id).textContent = t('setup.' + key);
    $('language-label').textContent = t('settings.lang');
    $('provider-custom').textContent = t('setup.custom');
    $('model').placeholder = t('setup.model.ph');
    $('compatibility-label').textContent=t('providers.compatibility');
    for (const [id,key] of Object.entries({'load-models':'providers.load','context-label':'providers.context','tools-label':'providers.tools','vision-label':'providers.vision','usage-label':'providers.usage','token-label':'providers.tokens',})) $(id).textContent=t(key);
    $('show-key').textContent = t($('api-key').type === 'password' ? 'setup.key.show' : 'setup.key.hide');
    showNotice();
    if (!adding) translateApps();
    if (adding) { $('setup-title').textContent=t('providers.add'); $('test-provider').textContent=t('providers.save'); }
    const options=$('model-list').options;
    if(options.length) options[0].textContent=t('providers.choose');
    for(let i=1;i<options.length;i++) options[i].textContent=options[i].value+(options[i].disabled?' · '+t('providers.unsupported'):'');
    window.snapRememberLang(lang);
  }
  // The language chosen here is the one the first-run steps use, so they do not ask for it again (review 2026-12-01).
  function finished() { try { localStorage.setItem("snaplab-lang-picked", lang); } catch (_) { /* private mode: asked again */ } }
  $("setup-language").value = lang;
  $("setup-language").onchange = () => { lang = $("setup-language").value; translate(); };
  translate();
  // Presets come from the server (snaplab/presets.py, config.json or environment), so an address can change
  // without a release. A fixed preset (Snapscribe 1) shows only the key; its address stays editable on request.
  let presets = {};
  let urlOpen = false;
  function showNotice() {
    $("provider-notice").textContent = t("providers.notice") + ($("provider").value === "opencode" ? " " + t("providers.notice.opencode") : "");
  }
  $("show-key").onclick = () => { const k = $("api-key"); k.type = k.type === "password" ? "text" : "password"; translate(); };
  // No key yet: Claude Code or Codex CLI, already signed in on this PC, can be the model (Settings > Advanced later).
  function translateApps() {
    $("apps-or").textContent = t("setup.apps.or");
    $("apps-title").textContent = t("setup.apps.title");
    $("apps-help").textContent = t("setup.apps.help");
    $("apps-jump").textContent = t("setup.apps.jump");
    paintApps();
  }
  async function post(body) {
    const r = await fetch("/api/setup/cli", {method:"POST",headers:{"Content-Type":"application/json","X-SnapLab":"1"},body:JSON.stringify(body)});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.status);
    return j;
  }
  function paintApps() {
    const list = $("apps-list");
    list.replaceChildren();
    for (const a of apps) {
      const row = document.createElement("div"); row.className = "setup-app";
      const text = document.createElement("div"); text.className = "setup-app-text";
      const b = document.createElement("b"); b.textContent = a.label + " (" + a.program + ")";
      const small = document.createElement("small");
      small.textContent = !a.installed ? t("setup.apps.missing") : a.signed_in ? t("setup.apps.ready") : t("setup.apps.notsigned");
      text.append(b, small);
      const btn = document.createElement("button"); btn.type = "button"; btn.className = "btn " + (a.installed && a.signed_in ? "primary" : "ghost") + " small";
      if (a.installed && a.signed_in) {
        btn.textContent = t("setup.apps.use");
        btn.onclick = async () => {
          for (const x of list.querySelectorAll("button")) x.disabled = true;
          $("apps-status").textContent = t("setup.apps.testing", {program: a.program});
          try { await post({action: "use", app: a.id}); finished(); location.replace("/"); }
          catch (e) { $("apps-status").textContent = t("setup.apps.failed", {program: a.program, why: e.message}); for (const x of list.querySelectorAll("button")) x.disabled = false; }
        };
      } else if (a.can_open) {
        btn.textContent = t(a.installed ? "setup.apps.signin" : "setup.apps.install");
        btn.onclick = async () => {
          try { await post({action: "open", app: a.id, step: a.installed ? "signin" : "install"}); $("apps-status").textContent = t("setup.apps.opened"); }
          catch (e) { $("apps-status").textContent = e.message; }
        };
      } else {
        btn.textContent = t("setup.apps.check");
        btn.onclick = () => loadApps(true);
      }
      row.append(text, btn);
      list.append(row);
    }
    if (apps.some(a => !(a.installed && a.signed_in))) {
      const again = document.createElement("button"); again.type = "button"; again.className = "btn ghost small";
      again.textContent = t("setup.apps.check"); again.onclick = () => loadApps(true);
      list.append(again);
    }
  }
  async function loadApps(fresh) {
    if (adding) return;
    try {
      const r = await fetch("/api/cli" + (fresh ? "?fresh=1" : ""), {headers:{"X-SnapLab":"1"}});
      if (!r.ok) return;
      apps = (await r.json()).apps || [];
      $("setup-apps").hidden = !apps.length;
      // A signed-in app is the quickest start: a link at the top jumps down to it (on a PC it is below the fold).
      $("apps-jump").hidden = !apps.some(a => a.installed && a.signed_in);
      paintApps();
    } catch { /* the key form still works */ }
  }
  $("apps-jump").onclick = () => $("setup-apps").scrollIntoView({behavior: "smooth", block: "start"});
  loadApps(false);
  function showFields() {
    const fixed = !!(presets[$("provider").value] || {}).fixed_model;
    for (const id of ["model-label", "model", "load-models"]) $(id).hidden = fixed;
    for (const id of ["url-label", "base-url"]) $(id).hidden = fixed && !urlOpen;
    $("edit-url").hidden = !fixed || urlOpen;
    if (fixed) $("model-list").hidden = true;
    $("snapscribe-hint").hidden = $("provider").value !== "snapscribe";
  }
  function applyPreset() {
    const p = presets[$("provider").value] || {base_url:"", model:"", context_limit:32768, vision:false};
    $("base-url").value = p.base_url || "";
    $("model").value = p.model || "";
    $("context-limit").value = p.context_limit || 32768;
    $("supports-vision").checked = !!p.vision;
    $("model-list").hidden = true;
    showFields();
  }
  $("provider").onchange = () => { clearEndpointKey(); urlOpen = false; applyPreset(); showNotice(); };
  $("edit-url").onclick = () => { urlOpen = true; showFields(); $("base-url").focus(); };
  fetch("/api/setup/presets", {headers:{"X-SnapLab":"1"}}).then(r => r.ok ? r.json() : Promise.reject())
    .then(result => {
      presets = result.presets || {};
      for (const option of $("provider").options) if (presets[option.value] && option.value !== "custom") option.textContent = presets[option.value].label;
      applyPreset();
    })
    .catch(() => { urlOpen = true; showFields(); });
  showFields();
  const payloadFor = () => ({provider:$("provider").value,base_url:$("base-url").value,model:$("model").value,key:$("api-key").value,
    context_limit:Number($("context-limit").value),tools:$("supports-tools").checked,vision:$("supports-vision").checked,
    stream_usage:$("stream-usage").checked,token_parameter:$("token-parameter").value});
  $("load-models").onclick = async () => {
    const version=endpointVersion;
    $("load-models").disabled=true;
    const payload=payloadFor();
    try {
      const response=await fetch('/api/providers/models',{method:'POST',headers:{'Content-Type':'application/json','X-SnapLab':'1'},body:JSON.stringify(payload)});
      payload.key=''; const result=await response.json(); if(!response.ok) throw Error();
      if(version!==endpointVersion)return;
      catalog=result.models; const select=$("model-list");select.replaceChildren();
      const first=document.createElement('option');first.value='';first.textContent=t('providers.choose');select.append(first);
      for(const model of catalog){const option=document.createElement('option');option.value=model.id;option.disabled=!model.supported;option.textContent=model.id+(model.supported?'':' - '+t('providers.unsupported'));select.append(option);}
      select.hidden=false; $("setup-status").textContent='';
    } catch { if(version===endpointVersion)$("setup-status").textContent=t('providers.listfailed'); }
    finally {payload.key='';$("load-models").disabled=false;}
  };
  $("model-list").onchange=()=>{const m=catalog.find(m=>m.id===$("model-list").value);if(!m)return;$("model").value=m.id;$("context-limit").value=m.context_limit;$("supports-tools").checked=m.tools;$("supports-vision").checked=m.vision;};
  $("provider-form").onsubmit = async event => {
    event.preventDefault();
    const button = $("test-provider"), status = $("setup-status");
    button.disabled = true;
    status.textContent = t("setup.testing");
    const payload = payloadFor();
    $("api-key").value = "";
    try {
      const response = await fetch(adding ? "/api/providers" : "/api/setup/provider", {method:"POST",headers:{"Content-Type":"application/json","X-SnapLab":"1","X-SnapLab-Language":lang},body:JSON.stringify(payload)});
      payload.key = "";
      const result = await response.json();
      if (!response.ok) { const error=new Error('Provider setup failed');error.code=result.error_code;throw error; }
      if (!adding) finished();
      location.replace(adding ? "/#/settings" : "/");
    } catch (error) {
      payload.key = "";
      status.textContent = error.code ? t("err.code."+error.code) : t("setup.failed");
      button.disabled = false;
    }
  };
})();
