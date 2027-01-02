// adminlist.js — the lists of the administration (admin.html). A list says that it is loading, and if that fails it
// says so and offers to try again: an empty list must mean that there is nothing. Texts: T of admin.html.

// JSON of an address. Throws for every status but 2xx, for an answer that is no JSON and after `ms` without one;
// without a valid session it leads to the sign-in.
async function listJson(url, ms) {
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), ms || 30000);
  try {
    const r = await fetch(url, { signal: stop.signal });
    if (r.status === 401) location.href = '/login?next=' + encodeURIComponent(location.pathname);
    const d = await r.json().catch(() => undefined);
    if (!r.ok || d === undefined) throw Object.assign(new Error('HTTP ' + r.status), { status: r.status, text: d && d.error });
    return d;
  } finally { clearTimeout(timer); }
}

// Runs `load`, which fills the elements `ids`. Returns what it returns, or undefined after an error.
async function fillList(ids, load) {
  const boxes = ids.map(id => document.getElementById(id)).filter(Boolean);
  const note = (box, text, retry) => {
    const p = document.createElement('p');
    p.className = 'list-note';
    p.setAttribute('role', retry ? 'alert' : 'status');
    p.style.cssText = `font-size:0.85rem;padding:0.5rem 0;color:var(${retry ? '--danger' : '--text-2'})`;
    p.textContent = text;
    if (retry) {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'btn-sm'; b.style.marginLeft = '0.6rem';
      b.textContent = T.list_retry;
      b.addEventListener('click', () => fillList(ids, load));
      p.append(b);
    }
    box.replaceChildren(p);
  };
  boxes.forEach(box => { if (!box.children.length || box.querySelector('.list-note')) note(box, T.list_loading); });
  try {
    return await load();
  } catch (e) {
    console.warn(e);
    boxes.forEach(box => note(box, T.list_failed + (e.text ? ' ' + e.text : e.status ? ` (${e.message})` : ''), true));
  }
}
