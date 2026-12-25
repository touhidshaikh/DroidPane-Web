// Shared by all pages: footer, links from config.js, and the newest release from GitHub.
{
  const $$ = (s) => document.querySelectorAll(s);
  const host = location.hostname.match(/^([\w-]+)\.github\.io$/i);
  const folder = location.pathname.split("/")[1];
  const repo = SITE.repo || (host && folder && !folder.includes(".") ? `${host[1]}/${folder}` : "");

  document.querySelector("footer").innerHTML = `<div class="in">
    <div><p>DroidPane for Linux, Windows and Mac is free software under the GNU GPL, version 3 or later, and comes without any warranty. The Android app has its own licence.</p>
    <p>Android and Google Play are trademarks of Google LLC. Windows is a trademark of Microsoft. Mac and macOS are trademarks of Apple Inc. Linux is a registered trademark of Linus Torvalds. DroidPane is not connected with or endorsed by them.</p>
    <p>Published by <span data-publisher></span></p></div>
    <div><a href="index.html#download">Download</a><a href="index.html#features">Features</a><a href="index.html#questions">Questions</a></div>
    <div><a href="privacy.html">Privacy policy</a><a href="legal.html">Licences and legal</a><a data-repo="">Source code</a></div></div>`;

  const fill = (sel, value, missing) => $$(sel).forEach((e) => {
    e.textContent = value || missing;
    e.classList.toggle("unset", !value);
  });
  fill("[data-publisher]", SITE.publisher, "add your name in config.js");
  fill("[data-email]", SITE.email, "add your email in config.js");
  $$("[data-ads]").forEach((e) => { e.hidden = SITE.ads !== (e.dataset.ads === "on"); });

  $$("[data-repo]").forEach((a) => {
    if (repo) a.href = `https://github.com/${repo}${a.dataset.repo}`;
    else a.title = "Set the GitHub repository in config.js";
  });
  const play = document.getElementById("play");
  if (play && SITE.playUrl) {
    play.href = SITE.playUrl;
    play.textContent = "Get it on Google Play";
    play.removeAttribute("aria-disabled");
  }

  const files = [...$$("[data-file]")];
  if (files.length) {
    const label = (f, text) => { f.querySelector("span").textContent = text; };
    for (const f of files) {
      if (repo) f.href = `https://github.com/${repo}/releases/latest`;
      else { f.setAttribute("aria-disabled", "true"); label(f, "soon"); }
    }
    if (repo) {
      fetch(`https://api.github.com/repos/${repo}/releases/latest`)
        .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
        .then((rel) => {
          for (const f of files) {
            const a = rel.assets.find((x) => new RegExp(f.dataset.file).test(x.name));
            if (!a) { label(f, "not in this release"); continue; }
            f.href = a.browser_download_url;
            label(f, `${(a.size / 1e6).toFixed(a.size < 1e7 ? 1 : 0)} MB`);
          }
          const day = new Date(rel.published_at).toLocaleDateString(undefined, { dateStyle: "long" });
          const p = document.getElementById("rel"), link = p.querySelector("a");
          link.href = rel.html_url;
          p.prepend(`Version ${rel.tag_name.replace(/^v/, "")}, ${day}. `);
        })
        .catch(() => {}); // no release yet, or GitHub is unreachable: the buttons open the release page
    }
  }

  const tabs = [...$$("[role=tab]")];
  if (tabs.length) {
    const pick = (t, focus) => {
      for (const x of tabs) {
        x.setAttribute("aria-selected", x === t);
        x.tabIndex = x === t ? 0 : -1;
        document.getElementById(x.getAttribute("aria-controls")).hidden = x !== t;
      }
      if (focus) t.focus();
    };
    tabs.forEach((t, i) => {
      t.onclick = () => pick(t);
      t.onkeydown = (e) => {
        const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (d) pick(tabs[(i + d + tabs.length) % tabs.length], true);
      };
    });
    const ua = navigator.userAgent, phone = /Android|iPhone|iPad/.test(ua) || (/Mac/.test(ua) && navigator.maxTouchPoints > 1);
    const mine = phone ? "" : /Windows/.test(ua) ? "windows" : /Mac/.test(ua) ? "mac" : /Linux|X11/.test(ua) ? "linux" : "";
    pick(document.getElementById(`t-${mine || "windows"}`));
    if (mine) document.getElementById("heroGet").textContent = { windows: "Download for Windows", mac: "Download for Mac", linux: "Download for Linux" }[mine];
  }
}
