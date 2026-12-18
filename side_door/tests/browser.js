// © 2026 Pintjes. All rights reserved. See LICENSE.
// An app for test_browser.py, written the way real ones are once minified. It
// says what it sees and what it manages to do in a real browser, then goes to
// "/browser-end", which shows it.
(async () => {
  const seen = {};
  const check = async (name, what) => {
    try { seen[name] = await what(); } catch (error) { seen[name] = `${error.name}: ${error.message}`; }
  };
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  const body = document.body;

  // The address, as the common routers read it
  await check("react", () => { let{window:i=document.defaultView}={};let{pathname:e}=i.location;return e});
  await check("vue", () => { let f=(e,t)=>{let{pathname:n}=t;return e+n},{history:t,location:n}=window;return[f(``,n),f(``,location)]});
  await check("nanostores", () => { let e=new URL(location.href.replace(/#$/,``),`http://a`);return e.pathname});
  const loads = Number(sessionStorage.getItem("loads") || 0) + 1;
  sessionStorage.setItem("loads", loads);
  if(document.URL!==location.href&&loads<5){location.href=location.href;return}
  seen.svelte = loads;

  // What the app sends
  await check("request", async () => (await fetch(new Request("/echo-post", { method: "POST", body: "saved" }))).text());
  await check("beacon", async () => {
    navigator.sendBeacon("/echo-post?beacon", "bye");
    await wait(300);
    return (await fetch("/posted")).json();
  });

  // Addresses put on elements
  const put = (tag, name, value) => { const e = document.createElement(tag); e[name] = value; body.append(e); return e; };
  await check("srcset", () => put("img", "srcset", "/a.png 1x, /b.png 2x").srcset);
  await check("object", () => put("object", "data", "/x.bin").data);
  await check("track", () => put("track", "src", "/x.vtt").src);
  await check("drawing", () => {
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", "/icons.svg#one");
    const first = use.getAttribute("href");
    use.setAttribute("href", "#two");
    return [first, use.getAttribute("href")];
  });
  await check("module", async () => (await import(`/module.js`)).default);
  await check("importmap", async () => (await import("mapped")).default);

  // Channels: heard inside the app, not by the rest of the address
  await check("channel", async () => {
    const heard = [];
    const outside = put("iframe", "title", "outside").contentWindow;
    const here = new BroadcastChannel("news"), other = new BroadcastChannel("news");
    other.onmessage = (event) => heard.push("app " + event.data);
    new outside.BroadcastChannel("news").onmessage = (event) => heard.push("outside " + event.data);
    here.postMessage("hello");
    await wait(300);
    return [here.name, heard];
  });

  // Nothing in the script tells where this goes: Side Door brings it back
  sessionStorage.setItem("seen", JSON.stringify(seen));
  location = "/browser-end";
})();
