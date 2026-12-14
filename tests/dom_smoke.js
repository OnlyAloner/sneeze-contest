/* Крошечный DOM поверх quickjs: проверяем ту часть app.js, до которой без
   микрофона не добраться иначе — сертификат чемпиона.

   Это не полифил браузера, а ровно те несколько методов, которых просит
   app.js. Смысл один: увидеть, что бумага предлагается владельцу ключа, что
   чужому её не показывают и что адрес запроса собирается с именем и фамилией.
   Ошибку здесь иначе видно только глазами и только победителю. */
import * as std from "std";

globalThis.setTimeout = (fn) => { fn(); return 0; };

const ids = {};
const log = { fetched: [], errors: [] };

class Node {
  constructor(tag) {
    this.tag = tag;
    this.dataset = {};
    this.style = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
    this.hidden = false;
    this.value = "";
    this.textContent = "";
    this._html = "";
    this.handlers = {};
    this.disabled = false;
  }
  get innerHTML() { return this._html; }
  set innerHTML(html) {
    this._html = String(html);
    // Свежие узлы из разметки регистрируем по id — дальше их ищет сам app.js.
    for (const m of this._html.matchAll(/id="([a-z]+)"/g)) ids[m[1]] = new Node("div");
  }
  set outerHTML(html) { this._html = String(html); }
  addEventListener(name, fn) { this.handlers[name] = fn; }
  querySelector() { return new Node("any"); }
  querySelectorAll() { return []; }
  scrollIntoView() {}
  focus() {}
}

const node = (tag) => new Node(tag);
for (const id of ["go", "hint", "level", "card", "rows", "cert"]) ids[id] = node("div");

globalThis.document = {
  getElementById: (id) => ids[id] || null,
  querySelector: () => node("div"),
  createElement: (tag) => node(tag),
};
globalThis.window = { MediaRecorder: null };
globalThis.navigator = {};
globalThis.performance = { now: () => 0 };
globalThis.localStorage = {
  data: {},
  getItem(key) { return this.data[key] || null; },
  setItem(key, value) { this.data[key] = String(value); },
};
globalThis.URL = { createObjectURL: () => "blob:paper" };
globalThis.fetch = (url) => {
  log.fetched.push(url);
  return Promise.resolve({ ok: true, blob: () => Promise.resolve({}) });
};

const ID = "abcdef0123456789";
ids.cert.dataset.top = ID;
localStorage.setItem("apchi.mine", JSON.stringify([{ id: ID, token: "ключ" }]));

std.loadFile("static/app.js") || (() => { throw new Error("нет app.js"); })();
eval(std.loadFile("static/app.js"));

function check(what, ok) {
  if (!ok) log.errors.push(what);
}

check("чемпиону предложена бумага", ids.cert.hidden === false);
check("в блоке есть форма", ids.cert.innerHTML.includes("«НАЧХАЛ»"));
check("форма нашлась", !!ids.certform);

ids.first.value = "Михаил";
ids.last.value = "Попов";
ids.certform.handlers.submit({ preventDefault() {} });
check("запрос ушёл", log.fetched.length === 1);
const url = log.fetched[0] || "";
check("в адресе ключ и имя", url.includes("id=" + ID) && url.includes("first=") &&
      url.includes("last=") && url.includes("token="));

// Чужой рекорд: ключа нет — блока нет.
ids.cert.hidden = false;
localStorage.setItem("apchi.mine", "[]");
ids.cert.dataset.top = "0000000000000000";
eval(std.loadFile("static/app.js"));
check("чужому бумагу не показали", ids.cert.hidden === true);

if (log.errors.length) {
  std.err.puts("провалено: " + log.errors.join("; ") + "\n");
  std.exit(1);
}
std.out.puts("ok\n");
