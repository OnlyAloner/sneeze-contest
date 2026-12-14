/* Запись чиха в браузере.
 *
 * Микрофон открывается только по нажатию — иначе браузер и не даст. Пока идёт
 * запись, тот же поток слушает AnalyserNode: он рисует полоску уровня и сам
 * останавливает запись, когда после всплеска стало тихо. Десять секунд —
 * жёсткий предел: чих в них помещается с запасом, а чужой монолог — нет.
 */
(function () {
  "use strict";

  var go = document.getElementById("go");
  var hint = document.getElementById("hint");
  var level = document.getElementById("level");
  var card = document.getElementById("card");
  var rows = document.getElementById("rows");

  var MAX_MS = 10000;      // дольше не пишем
  var TAIL_MS = 1200;      // столько тишины после всплеска — и хватит
  var LOUD = 0.08;         // что считать всплеском (rms)

  var state = "idle";      // idle | rec | sending
  var recorder = null, stream = null, ctx = null, chunks = [], timer = null;
  var peak = 0, quietSince = 0, startedAt = 0, saved = null;

  function say(text) { hint.textContent = text; }

  function pick() {
    var want = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus",
                "audio/mp4", "audio/mpeg"];
    for (var i = 0; i < want.length; i++) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported(want[i])) return want[i];
    }
    return "";
  }

  function release() {
    if (timer) { cancelAnimationFrame(timer); timer = null; }
    if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; }
    if (ctx) { ctx.close().catch(function () {}); ctx = null; }
    level.style.width = "0%";
  }

  function watch(analyser) {
    var buf = new Float32Array(analyser.fftSize);
    function tick() {
      timer = requestAnimationFrame(tick);
      analyser.getFloatTimeDomainData(buf);
      var sum = 0;
      for (var i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
      var rms = Math.sqrt(sum / buf.length);
      // Шкала логарифмическая: на линейной всё тихое слипается у нуля.
      var db = 20 * Math.log10(Math.max(rms, 1e-6));
      var width = Math.max(0, Math.min(100, (db + 60) * (100 / 60)));
      level.style.width = width.toFixed(1) + "%";
      level.classList.toggle("hot", rms > LOUD);

      var now = performance.now();
      if (rms > peak) peak = rms;
      if (peak > LOUD) {
        if (rms < peak * 0.12) {
          if (!quietSince) quietSince = now;
          else if (now - quietSince > TAIL_MS) stop();
        } else { quietSince = 0; }
      }
      if (now - startedAt > MAX_MS) stop();
    }
    tick();
  }

  function stop() {
    if (state !== "rec" || !recorder) return;
    state = "sending";
    try { recorder.stop(); } catch (err) { /* уже остановлен */ }
  }

  function start() {
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      say("Этот браузер не умеет записывать звук. Chrome, Firefox или Safari посвежее — умеют.");
      return;
    }
    var type = pick();
    go.disabled = true;
    say("Разрешаю микрофон…");
    navigator.mediaDevices.getUserMedia({
      audio: {
        // Всё, что выравнивает громкость, здесь враг: конкурс ровно про неё.
        echoCancellation: false, noiseSuppression: false, autoGainControl: false
      }
    }).then(function (got) {
      stream = got;
      chunks = []; peak = 0; quietSince = 0; startedAt = performance.now();
      recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      recorder.ondataavailable = function (ev) { if (ev.data && ev.data.size) chunks.push(ev.data); };
      recorder.onstop = function () { send(recorder.mimeType || type); };
      recorder.start();
      state = "rec";
      go.disabled = false;
      go.textContent = "Хватит, отправляй";
      go.classList.add("rec");
      card.hidden = true;
      say("Слушаю. Помолчи секунду — и чихай.");

      ctx = new (window.AudioContext || window.webkitAudioContext)();
      var analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      ctx.createMediaStreamSource(stream).connect(analyser);
      watch(analyser);
    }).catch(function (err) {
      go.disabled = false;
      state = "idle";
      say(err && err.name === "NotAllowedError"
        ? "Без микрофона конкурса не будет: разреши доступ в адресной строке."
        : "Микрофон не открылся: " + (err && err.message ? err.message : err));
    });
  }

  function send(mime) {
    release();
    go.classList.remove("rec");
    go.textContent = "Чихнуть в микрофон";
    var type = (mime || "audio/webm").split(";")[0];
    var blob = new Blob(chunks, { type: type });
    if (blob.size < 2000) {
      state = "idle";
      say("Запись пустая. Нажми ещё раз и чихни поближе к микрофону.");
      return;
    }
    go.disabled = true;
    say("Судья слушает…");
    card.hidden = false;
    card.className = "card waiting";
    card.innerHTML = '<p class="wait">Меряю размах, слушаю ушами whisper, зову судью…</p>';

    fetch("/api/sneeze", { method: "POST", headers: { "Content-Type": type }, body: blob })
      .then(function (res) { return res.json().then(function (data) { return { res: res, data: data }; }); })
      .then(function (out) {
        state = "idle";
        go.disabled = false;
        if (!out.data.ok) { trouble(out.data.error || "судья развёл руками"); return; }
        show(out.data);
      })
      .catch(function () {
        state = "idle"; go.disabled = false;
        trouble("связь оборвалась, чих не доехал");
      });
  }

  function trouble(text) {
    card.className = "card bad";
    card.innerHTML = "<p>" + escape(text) + "</p>";
    say("Нажми, помолчи секунду — и чихай.");
  }

  function escape(text) {
    var box = document.createElement("div");
    box.textContent = text;
    return box.innerHTML;
  }

  function show(data) {
    saved = { id: data.id, token: data.token };
    var m = data.metrics;
    var beats = data.score >= data.record && data.record > 0;
    card.className = "card" + (data.sneeze ? (beats ? " best" : " good") : " bad");
    var head = data.sneeze
      ? (beats ? "Это рекорд доски!" : "Место " + data.place + " из живущих")
      : "Это не чих: " + escape(data.kind);
    var html = ""
      + '<div class="score"><b>' + data.score + '</b><span>из 100</span></div>'
      + '<p class="head">' + head + "</p>"
      + '<p class="say">' + escape(data.verdict) + "</p>"
      + '<ul class="facts">'
      + "<li>размах над комнатой <b>" + m.punch_db + " дБ</b></li>"
      + "<li>подъём " + m.attack_ms + " мс</li>"
      + "<li>всплеск " + m.burst_ms + " мс</li>"
      + "<li>высоких частот " + Math.round(m.hf_ratio * 100) + "%</li>"
      + (m.clip_pct > 2 ? "<li class='warn'>микрофон захлебнулся на " + m.clip_pct + "% отсчётов</li>" : "")
      + "</ul>"
      + (data.tip ? '<p class="tip">' + escape(data.tip) + "</p>" : "");
    if (data.sneeze) {
      html += '<form class="save" id="save"><input id="name" maxlength="24" '
        + 'placeholder="Как записать тебя на доску" autocomplete="nickname">'
        + '<button type="submit">На доску</button></form>';
    }
    card.innerHTML = html;
    say(data.sneeze ? "Впиши имя — и чих встанет в таблицу." : "Попробуй ещё раз: нужен настоящий чих.");
    var form = document.getElementById("save");
    if (form) form.addEventListener("submit", keep);
  }

  function keep(ev) {
    ev.preventDefault();
    var input = document.getElementById("name");
    var name = (input.value || "").trim();
    if (name.length < 2) { input.focus(); return; }
    var button = ev.target.querySelector("button");
    button.disabled = true;
    fetch("/api/save", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: saved.id, token: saved.token, name: name })
    }).then(function (res) { return res.json(); })
      .then(function (data) {
        if (!data.ok) { button.disabled = false; trouble(data.error || "не записалось"); return; }
        remember(saved.id, saved.token);
        rows.innerHTML = data.html;
        bind();
        document.getElementById("cert").dataset.top = data.top || "";
        card.querySelector(".save").outerHTML =
          '<p class="done">Записан на доску, место ' + data.place
          + (data.champion ? ". Сертификат «НАЧХАЛ» ждёт под доской." : ". Ссылку можно слать друзьям.")
          + "</p>";
        if (data.champion) offer(true);
        else document.querySelector(".leaderboard").scrollIntoView({ behavior: "smooth" });
      })
      .catch(function () { button.disabled = false; trouble("не дошло до доски"); });
  }

  /* Свои чихи: ключ от каждого лежит только здесь, в браузере. Он и есть
   * доказательство, что рекорд твой, — по нему выдаётся сертификат. */
  var MINE = "apchi.mine";

  function mine() {
    try { return JSON.parse(localStorage.getItem(MINE) || "[]"); }
    catch (err) { return []; }
  }

  function remember(id, token) {
    try {
      var all = mine().filter(function (item) { return item.id !== id; });
      all.unshift({ id: id, token: token });
      localStorage.setItem(MINE, JSON.stringify(all.slice(0, 20)));
    } catch (err) { /* приватный режим — переживём */ }
  }

  function keyFor(id) {
    var found = mine().filter(function (item) { return item.id === id; })[0];
    return found ? found.token : null;
  }

  /* Сертификат «НАЧХАЛ»: форма под доской, превью и кнопка скачать. */
  function offer(scroll) {
    var box = document.getElementById("cert");
    var id = box.dataset.top;
    var token = id && keyFor(id);
    if (!token) { box.hidden = true; box.innerHTML = ""; return; }
    certificate(id, token, scroll);
  }

  function certificate(id, token, scroll) {
    var box = document.getElementById("cert");
    box.hidden = false;
    box.innerHTML = ""
      + "<h3>Сертификат «НАЧХАЛ»</h3>"
      + "<p>Первое место — твоё. Впиши имя и фамилию, как их печатать на бумаге.</p>"
      + '<form id="certform"><input id="first" maxlength="20" placeholder="Имя" autocomplete="given-name">'
      + '<input id="last" maxlength="20" placeholder="Фамилия" autocomplete="family-name">'
      + "<button type=\"submit\">Выписать</button></form>"
      + '<div id="certout"></div>';
    document.getElementById("certform").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var first = document.getElementById("first").value.trim();
      var last = document.getElementById("last").value.trim();
      var out = document.getElementById("certout");
      if (first.length < 2 || last.length < 2) {
        out.innerHTML = '<p class="warn">Нужны и имя, и фамилия.</p>';
        return;
      }
      var url = "/cert.png?id=" + encodeURIComponent(id)
        + "&token=" + encodeURIComponent(token)
        + "&first=" + encodeURIComponent(first)
        + "&last=" + encodeURIComponent(last);
      out.innerHTML = "<p>Печатаю…</p>";
      fetch(url).then(function (res) {
        if (!res.ok) return res.text().then(function (why) { throw new Error(why); });
        return res.blob();
      }).then(function (blob) {
        var href = URL.createObjectURL(blob);
        out.innerHTML = '<img class="paper" alt="Сертификат «НАЧХАЛ»">'
          + '<a class="down" download="nachhal.png">Скачать сертификат</a>';
        out.querySelector("img").src = href;
        out.querySelector("a").href = href;
      }).catch(function (err) {
        out.innerHTML = '<p class="warn">' + escape(err.message || "не выписался") + "</p>";
      });
    });
    if (scroll) box.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  /* Прослушивание чужих чихов: играет всегда только один. */
  var playing = null;
  function bind() {
    rows.querySelectorAll(".play").forEach(function (button) {
      button.addEventListener("click", function () {
        if (playing) { playing.pause(); playing = null; }
        var sound = new Audio(button.dataset.src);
        playing = sound;
        button.textContent = "⏸";
        sound.onended = sound.onpause = function () { button.textContent = "▶"; };
        sound.play().catch(function () { button.textContent = "▶"; });
      });
    });
  }

  go.addEventListener("click", function () {
    if (state === "rec") stop(); else if (state === "idle") start();
  });
  bind();
  offer(false);        // вернулся чемпион — бумага ждёт его на месте
})();
