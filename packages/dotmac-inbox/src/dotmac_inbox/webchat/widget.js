/* Website chat window. Served by the integrator's visitor door; a company adds
   one script tag. Everything anybody typed is put on the page as text only. */
(function () {
  "use strict";
  var script = document.currentScript;
  if (!script || !script.src) return;
  var base = script.src.replace(/\/widget\.js(\?.*)?$/, "");
  var slot = "dm-chat:" + base;
  var state = null;
  var open = false;
  var timer = null;
  var waiting = false; // a read was refused and said
  var draft = null; // id of the message being sent, kept for a retry

  function key(value) {
    try {
      if (value === undefined) return window.localStorage.getItem(slot) || "";
      if (value) window.localStorage.setItem(slot, value);
      else window.localStorage.removeItem(slot);
    } catch (e) { /* no storage: the chat lasts as long as the page */ }
    if (value !== undefined) memory = value;
    return memory;
  }
  var memory = "";
  function held() { return key() || memory; }

  function call(method, action, body, raw) {
    var headers = {};
    if (held()) headers["X-Chat-Key"] = held();
    if (body !== undefined) {
      headers["Content-Type"] = raw ? "application/octet-stream" : "application/json";
    }
    return fetch(base + "/" + action, {
      method: method,
      headers: headers,
      credentials: "omit",
      body: body === undefined ? undefined : raw ? body : JSON.stringify(body)
    }).then(function (response) {
      if (response.status === 404 && action === "state") { remove(); throw new Error("shut"); }
      var later = { 413: "too_large", 429: "too_many", 503: "later" }[response.status];
      if (later) {
        var wait = new Error(later);
        wait.code = later;
        throw wait;
      }
      return response.json().then(function (data) {
        if (!response.ok) {
          var refused = new Error(data.error || "later");
          refused.code = data.error || "later";
          throw refused;
        }
        return data;
      });
    });
  }

  var SAID = {
    empty: "Write a message first.",
    too_long: "That is too long.",
    too_many: "Too many tries. Wait a little.",
    closed: "This chat has ended.",
    no_chat: "This chat is no longer available.",
    not_an_address: "That address cannot be used.",
    not_accepted: "That file cannot be sent.",
    too_large: "That file is too large.",
    later: "Not possible just now. Try again later."
  };

  function el(tag, text, style) {
    var node = document.createElement(tag);
    if (text) node.textContent = text;
    if (style) node.style.cssText = style;
    return node;
  }
  var FIELD = "width:100%;box-sizing:border-box;margin:4px 0;padding:8px;font:inherit;border:1px solid #999;border-radius:6px";
  var BUTTON = "margin:4px 4px 0 0;padding:8px 12px;font:inherit;cursor:pointer;border:1px solid #333;border-radius:6px;background:#fff;color:#111";

  var root = el("div", "", "position:fixed;right:16px;bottom:16px;z-index:2147483000;font:14px/1.4 sans-serif;color:#111");
  var toggle = el("button", "Chat", BUTTON);
  var panel = el("div", "", "display:none;width:320px;max-width:90vw;background:#fff;border:1px solid #333;border-radius:10px;padding:10px;margin-bottom:8px");
  var title = el("strong", "");
  var note = el("div", "", "margin:4px 0;color:#555");
  var log = el("div", "", "max-height:300px;overflow:auto");
  var form = el("div", "");
  var problem = el("div", "", "color:#a00");
  panel.append(title, note, log, form, problem);
  root.append(panel, toggle);

  function remove() {
    if (timer) window.clearTimeout(timer);
    root.remove();
  }

  function fail(error) { problem.textContent = SAID[error.code] || SAID.later; }

  function field(tag, label) {
    var node = el(tag, "", FIELD);
    node.placeholder = label;
    node.setAttribute("aria-label", label);
    return node;
  }

  function button(label, act) {
    var node = el("button", label, BUTTON);
    node.type = "button";
    node.addEventListener("click", function () {
      problem.textContent = "";
      node.disabled = true;
      act().then(function () { node.disabled = false; }, function (error) {
        node.disabled = false;
        fail(error);
      });
    });
    return node;
  }

  function newId() {
    return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  var drawn = "";
  function draw(data) {
    state = data;
    if (data.key) key(data.key);
    if (!data.chat && held() && !data.key) key("");
    title.textContent = data.title;
    note.textContent = data.open_now ? "" :
      data.away_text + (data.back_at ? " " + new Date(data.back_at).toLocaleString() : "");
    log.textContent = "";
    var chat = data.chat;
    if (chat && chat.place) {
      note.textContent = (note.textContent + " Your place in the queue: " + chat.place).trim();
    }
    (chat ? chat.messages : []).forEach(function (message) {
      var line = el("div", "", "margin:6px 0;white-space:pre-wrap;overflow-wrap:anywhere;text-align:" +
        (message.from === "you" ? "right" : "left"));
      if (message.name) line.append(el("div", message.name, "color:#555;font-size:12px"));
      line.append(el("span", message.text));
      log.append(line);
    });
    log.scrollTop = log.scrollHeight;
    // The boxes are redrawn only when what can be done changes, so that
    // typing is not lost while the answers are fetched.
    var shape = [chat ? chat.status : "new", chat && chat.confirmed, chat && chat.rate, data.files, data.can_confirm].join();
    if (shape !== drawn) { drawn = shape; boxes(data); }
  }

  function boxes(data) {
    form.textContent = "";
    var chat = data.chat;
    if (!chat) return startBoxes(data);
    form.append(button("Forget this chat", function () {
      return call("POST", "forget", {}).then(function () {
        key("");
        return poll();
      });
    }));
    if (chat.status === "closed") return closedBoxes(chat);
    var text = field("textarea", "Message");
    text.maxLength = data.max_characters;
    form.append(text, button("Send", function () {
      draft = draft || newId();
      return call("POST", "message", { text: text.value, id: draft }).then(function (next) {
        draft = null;
        text.value = "";
        draw(next);
      });
    }));
    if (data.files) {
      var file = el("input", "", FIELD);
      file.type = "file";
      file.setAttribute("aria-label", "File");
      form.append(file, button("Send file", function () {
        if (!file.files[0]) return Promise.resolve();
        return call("POST", "file", file.files[0], true).then(function (next) {
          file.value = "";
          draw(next);
        });
      }));
    }
    if (data.can_confirm && !chat.confirmed) confirmBoxes();
  }

  function startBoxes(data) {
    var name = field("input", "Your name");
    var address = field("input", "Your e-mail or phone number");
    var text = field("textarea", "Message");
    text.maxLength = data.max_characters;
    form.append(name, address, text, button("Start chat", function () {
      return call("POST", "start", {
        name: name.value,
        address: address.value,
        message: text.value,
        page: window.location.origin + window.location.pathname,
        id: newId()
      }).then(draw);
    }));
  }

  function confirmBoxes() {
    var address = field("input", "E-mail for the answer");
    var code = field("input", "Code");
    code.inputMode = "numeric";
    code.style.display = "none";
    var check = button("Confirm", function () {
      return call("POST", "confirm", { code: code.value }).then(function (answer) {
        if (!answer.confirmed) { problem.textContent = "That code did not work."; return null; }
        if (answer.key) key(answer.key);
        return poll();
      });
    });
    check.style.display = "none";
    form.append(address, button("Send a code", function () {
      return call("POST", "code", { address: address.value }).then(function (answer) {
        if (!answer.sent) { problem.textContent = SAID.later; return; }
        code.style.display = "";
        check.style.display = "";
      });
    }), code, check);
  }

  function closedBoxes(chat) {
    form.append(el("div", SAID.closed, "margin:6px 0"));
    if (chat.rate) {
      var score = el("select", "", FIELD);
      score.setAttribute("aria-label", "Rating");
      for (var value = chat.rate; value >= 1; value--) {
        var option = el("option", value + " of " + chat.rate);
        option.value = String(value);
        score.append(option);
      }
      var comment = field("textarea", "Comment");
      comment.maxLength = 1000;
      form.append(score, comment, button("Rate", function () {
        return call("POST", "rate", { score: Number(score.value), comment: comment.value }).then(draw);
      }));
    }
    form.append(button("New chat", function () {
      key("");
      return poll();
    }));
  }

  function poll() {
    return call("GET", "state").then(function (data) {
      draw(data);
    });
  }

  function loop() {
    if (timer) window.clearTimeout(timer);
    if (!open) return;
    poll().then(function () {
      if (waiting) problem.textContent = "";
      waiting = false;
    }, function (error) {
      if (error.code) { fail(error); waiting = true; }
    }).then(function () {
      timer = window.setTimeout(loop, 5000);
    });
  }

  toggle.addEventListener("click", function () {
    open = !open;
    panel.style.display = open ? "block" : "none";
    loop();
  });

  // Nothing is drawn unless the door answers this website.
  call("GET", "state").then(function (data) {
    document.body.appendChild(root);
    draw(data);
  }).catch(function (error) {
    // Only a website on the list is told to wait; anybody else gets nothing.
    if (error.code !== "too_many" && error.code !== "later") return;
    document.body.appendChild(root);
    fail(error);
    waiting = true;
  });
})();
