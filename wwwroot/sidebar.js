"use strict";

const content = document.querySelector("#content");
const statusText = document.querySelector("#status");
const notice = document.querySelector("#notice");
const caseTemplate = document.querySelector("#case-template");
const sendDialog = document.querySelector("#confirm-send");
const edits = new Map();
const sentHere = new Set();
let session;
let view = new URLSearchParams(location.search).get("view") || "private";
let groupChoice = "";
let historyOpen = false;
let historyChoice = "";
let renderKey = "";
let version = 0;
let activeRefresh = false;
let sdkPromise;
let noticeTimer;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text) element.textContent = text;
  return element;
}

async function request(path, payload) {
  const options = { credentials: "same-origin", cache: "no-store" };
  if (payload !== undefined) {
    Object.assign(options, {
      method: "POST", headers: { "Content-Type": "application/json", "X-Support-Action": "sidebar" },
      body: JSON.stringify(payload)
    });
  }
  const response = await fetch("/api" + path, options);
  if (response.status === 204) return null;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(typeof body === "string" ? body : body?.detail ||
      (response.status === 401 ? "请在企业微信里重新打开侧栏。" : "请求失败，请稍后重试。"));
  }
  return body;
}

function toast(text) {
  notice.textContent = text;
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 4500);
}

function setView(next) {
  view = next;
  version += 1;
  renderKey = "";
  for (const tab of document.querySelectorAll("[data-view]")) {
    if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  content.replaceChildren(node("p", "empty", "正在加载…"));
  content.setAttribute("aria-busy", "true");
  void refresh();
}

async function initSdk() {
  if (!sdkPromise) {
    sdkPromise = (async () => {
      if (!window.ww) {
        await new Promise((resolve, reject) => {
          const sdk = document.createElement("script");
          sdk.src = "https://wwcdn.weixin.qq.com/node/open/js/wecom-jssdk-2.3.3.js";
          sdk.onload = resolve;
          sdk.onerror = () => reject(new Error("未能加载企业微信 JS-SDK。"));
          document.head.append(sdk);
        });
      }
      window.ww.register({
        corpId: session.corp, agentId: Number(session.agent),
        jsApiList: ["getCurExternalContact", "sendChatMessage"],
        getAgentConfigSignature: url => request("/js-signature?url=" + encodeURIComponent(url.split("#")[0]))
      });
      return window.ww;
    })().catch(error => { sdkPromise = null; throw error; });
  }
  return sdkPromise;
}

async function currentPlayer() {
  if (session.demo) return "demo-player";
  const sdk = await initSdk();
  const result = await sdk.getCurExternalContact();
  if (!result?.userId) throw new Error("请在外部玩家的私聊中打开聊天工具栏。");
  return result.userId;
}

function dateText(value) {
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  }).format(new Date(value));
}

function renderCase(item, player, waitStatus) {
  const fragment = caseTemplate.content.cloneNode(true);
  fragment.querySelector(".channel").textContent = item.channel;
  fragment.querySelector("time").textContent = dateText(item.at);
  fragment.querySelector("time").dateTime = item.at;
  fragment.querySelector(".question").textContent = item.text;
  const draft = item.draft;
  const input = fragment.querySelector("#reply");
  const claim = fragment.querySelector(".claim");
  const copy = fragment.querySelector("[data-action='copy']");
  const send = fragment.querySelector("[data-action='send']");
  const kindText = { reply: "待审核", ask: "需补问", investigate: "需核实", ignore: "无需答复" };
  claim.textContent = draft ? kindText[draft.kind] : "等待生成";
  claim.classList.toggle("investigate", draft?.kind === "investigate");
  input.value = edits.get(item.source) ?? draft?.reply ?? "";
  input.placeholder = draft ? "此消息没有待发送草稿" : waitStatus || "正在检索资料";
  input.disabled = !draft || draft.kind === "ignore";
  if (input.disabled) input.setAttribute("aria-label", input.placeholder);
  copy.disabled = input.disabled;
  send.disabled = input.disabled || item.pendingSend || sentHere.has(item.source);
  send.textContent = item.isGroup ? "标记已回复" : session.demo ? "确认发送（演示）" : "确认发送";
  input.addEventListener("input", () => edits.set(item.source, input.value));

  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(input.value);
      toast("已复制草稿");
    } catch {
      input.select();
      toast("剪贴板不可用，请复制已选文字。");
    }
  });
  send.addEventListener("click", async () => {
    if (!item.isGroup && !input.value.trim()) return;
    send.disabled = true;
    let reserved = false;
    let sendStarted = false;
    try {
      if (!item.isGroup) {
        sendDialog.returnValue = "cancel";
        sendDialog.showModal();
        const chosen = await new Promise(resolve =>
          sendDialog.addEventListener("close", () => resolve(sendDialog.returnValue), { once: true }));
        if (chosen !== "accept") return;
        const checkedPlayer = await currentPlayer();
        if (checkedPlayer !== player) throw new Error("当前私聊已经切换，请重新核对草稿。");
        await request("/draft/send-check", { source: item.source, player });
        reserved = true;
        if (!session.demo) {
          // 发送前再次绑定原会话，后台轮询本身从不触发向玩家发消息。
          if (await currentPlayer() !== player) throw new Error("当前私聊已经切换，请重新打开草稿。");
          sendStarted = true;
          const result = await (await initSdk()).sendChatMessage({ msgtype: "text", text: { content: input.value.trim() } });
          if (result?.errMsg && result.errMsg !== "sendChatMessage:ok") throw new Error("企微未确认发送，请到原会话核对。");
        }
      }
      sentHere.add(item.source);
      await request("/draft/sent", { source: item.source, player });
      edits.delete(item.source);
      toast(session.demo ? "演示回复已标记" : item.isGroup ? "已标记群内回复" : "已发送到当前会话");
      renderKey = "";
      await refresh();
    } catch (error) {
      if (reserved && !sendStarted && !sentHere.has(item.source)) {
        await request("/draft/not-sent", { source: item.source }).catch(() => {});
      }
      toast(reserved && sendStarted ? "请先查看原会话，核对消息是否已发送。" : error.message);
      renderKey = "";
      await refresh();
    } finally {
      send.disabled = sentHere.has(item.source);
    }
  });

  if (item.pendingSend) {
    claim.textContent = "请核对发送结果";
    const checks = node("div", "actions");
    for (const [label, endpoint] of [["原会话已收到", "/draft/sent"], ["原会话未发送", "/draft/not-sent"]]) {
      const check = node("button", "", label);
      check.type = "button";
      check.addEventListener("click", async () => {
        try {
          await request(endpoint, { source: item.source });
          renderKey = "";
          await refresh();
        } catch (error) { toast(error.message); }
      });
      checks.append(check);
    }
    fragment.querySelector(".reply-panel").append(checks);
  }

  fragment.querySelector(".reason").textContent = draft?.note || "";
  const sourceList = fragment.querySelector(".source-list");
  if (!draft?.evidence?.length) sourceList.append(node("p", "label", "暂无可引用的资料。"));
  for (const source of draft?.evidence || []) {
    const excerpt = node("div", "source");
    excerpt.append(node("strong", "", source.title), node("p", "", source.excerpt), node("small", "", source.basis));
    sourceList.append(excerpt);
  }
  if (draft?.missing?.length) sourceList.append(node("p", "label", "待补充 · " + draft.missing.join("、")));
  const form = fragment.querySelector(".ticket-form");
  if (item.ticket) {
    form.replaceWith(node("p", "label", "已移交 · " + item.ticket));
  } else {
    form.elements.details.value = draft?.bugSummary || "";
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const submit = form.querySelector("button");
      submit.disabled = true;
      try {
        const ticket = await request("/bugs", {
          source: item.source, title: form.elements.title.value,
          details: form.elements.details.value, confirmed: form.elements.confirmed.checked
        });
        toast(ticket.number + " 已移交技术");
        form.replaceWith(node("p", "label", "已移交 · " + ticket.number));
      } catch (error) {
        toast(error.message);
        submit.disabled = false;
      }
    });
  }
  return fragment;
}

function renderTickets(tickets) {
  if (!tickets.length) {
    content.replaceChildren(node("p", "empty", "暂无已移交的技术单。"));
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const ticket of tickets) {
    const card = node("article", "ticket");
    card.append(node("p", "ticket-meta", [ticket.number, ticket.channel, ticket.status].join(" · ")),
      node("h2", "", ticket.title), node("p", "", ticket.details));
    if (ticket.playerEvidence) {
      const evidence = node("details");
      evidence.append(node("summary", "", "查看玩家原反馈"), node("p", "", ticket.playerEvidence));
      card.append(evidence);
    }
    if (session.canTriage && ticket.status !== "已处理") {
      const form = node("form", "ticket-form");
      const label = node("label", "", "处理结果");
      const answer = node("textarea");
      answer.value = ticket.resolution;
      answer.maxLength = 2000;
      label.append(answer);
      const actions = node("div", "actions");
      for (const state of ["处理中", "已处理"]) {
        const button = node("button", "", state === "处理中" ? "接手" : "完成处理");
        button.type = "submit";
        button.value = state;
        actions.append(button);
      }
      form.append(label, actions);
      form.addEventListener("submit", async event => {
        event.preventDefault();
        try {
          await request("/bugs/" + encodeURIComponent(ticket.number), {
            status: event.submitter.value, resolution: answer.value
          });
          renderKey = "";
          await refresh();
        } catch (error) { toast(error.message); }
      });
      card.append(form);
    } else if (ticket.resolution) card.append(node("p", "", ticket.resolution));
    fragment.append(card);
  }
  content.replaceChildren(fragment);
}

function renderGroupHistory(history) {
  const details = node("details", "reply-panel group-history");
  details.open = historyOpen;
  details.addEventListener("toggle", () => { historyOpen = details.open; });
  details.append(node("summary", "", "Moect 群历史 · " + history.count + " 条文本"));
  if (!history.items.length) return details;

  const list = node("div", "group-list");
  list.setAttribute("aria-label", "已导入的群历史");
  const actions = node("div", "");
  const question = node("p", "question");
  const feedback = node("p", "");
  feedback.setAttribute("role", "status");
  let selected;
  const requestDraft = node("button", "", "生成答复草稿");
  requestDraft.type = "button";
  requestDraft.disabled = !history.modelReady;
  if (!history.modelReady) feedback.textContent = "配置模型 API 后可生成草稿。";
  const output = node("textarea", "");
  output.readOnly = true;
  output.hidden = true;
  output.setAttribute("aria-label", "历史消息答复草稿");
  for (const item of history.items) {
    const label = item.text.length > 140 ? item.text.slice(0, 140) + "…" : item.text;
    const entry = node("button", "", dateText(item.at) + "  " + label);
    entry.type = "button";
    entry.dataset.source = item.source;
    entry.setAttribute("aria-pressed", "false");
    entry.addEventListener("click", () => {
      // 切换消息时清空上一条草稿，确保显示内容始终属于所选消息。
      selected = item;
      historyChoice = item.source;
      question.textContent = item.text;
      feedback.textContent = history.modelReady ? "" : "配置模型 API 后可生成草稿。";
      output.value = "";
      output.hidden = true;
      for (const button of list.querySelectorAll("button"))
        button.setAttribute("aria-pressed", String(button === entry));
    });
    list.append(entry);
  }
  const selectedButton = [...list.children].find(x => x.dataset.source === historyChoice) ?? list.firstElementChild;
  selectedButton.click();
  requestDraft.addEventListener("click", async () => {
    const source = selected.source;
    requestDraft.disabled = true;
    feedback.textContent = "正在生成草稿…";
    try {
      const draft = await request("/history/draft", { source });
      if (selected.source !== source) return;
      output.value = draft.reply ?? "";
      output.hidden = !output.value;
      feedback.textContent = draft.note || (output.value ? "草稿已生成" : "这条消息无需答复");
    } catch (error) {
      if (selected.source === source) feedback.textContent = error.message;
    } finally {
      requestDraft.disabled = false;
    }
  });
  actions.append(question, requestDraft, feedback, output);
  details.append(list, actions);
  return details;
}

async function refresh() {
  if (!session || activeRefresh) return;
  const here = version;
  activeRefresh = true;
  try {
    if (view === "private") {
      const player = await currentPlayer();
      const data = await request("/draft/private?player=" + encodeURIComponent(player));
      if (here !== version) return;
      const key = JSON.stringify([player, data.item?.source, data.item?.draft?.kind, data.item?.ticket, data.item?.pendingSend]);
      if (key !== renderKey) {
        renderKey = key;
        content.replaceChildren(data.item && !sentHere.has(data.item.source)
          ? renderCase(data.item, player, data.status) : node("p", "empty", data.status));
      }
      statusText.textContent = session.demo ? "本地演示" : data.status;
    } else if (view === "groups") {
      const [data, history] = await Promise.all([request("/draft/groups"), request("/history/group")]);
      if (here !== version) return;
      statusText.textContent = data.status;
      const items = data.items.filter(item => !sentHere.has(item.source));
      const selected = items.find(item => item.source === groupChoice) || items[0];
      const key = JSON.stringify([selected?.source, items.map(x => [x.source, x.draft?.kind, x.ticket]),
        history.count, history.modelReady, history.items[0]?.source]);
      if (key === renderKey) return;
      renderKey = key;
      if (!selected) {
        content.replaceChildren(node("p", "empty", "暂无待处理的玩家群反馈。"));
        if (history.count) content.append(renderGroupHistory(history));
        return;
      }
      const list = node("div", "group-list");
      list.setAttribute("aria-label", "玩家群反馈列表");
      for (const item of items) {
        const entry = node("button", "", item.text.length > 72 ? item.text.slice(0, 72) + "…" : item.text);
        entry.type = "button";
        entry.setAttribute("aria-pressed", String(item.source === selected.source));
        entry.addEventListener("click", () => { groupChoice = item.source; renderKey = ""; void refresh(); });
        list.append(entry);
      }
      content.replaceChildren(list, renderCase(selected, "", data.model));
      if (history.count) content.append(renderGroupHistory(history));
    } else {
      const tickets = await request("/bugs");
      if (here !== version) return;
      const key = JSON.stringify(tickets);
      if (key !== renderKey) { renderKey = key; renderTickets(tickets); }
      statusText.textContent = session.demo ? "本地演示" : "技术移交";
    }
  } catch (error) {
    if (here === version) {
      content.replaceChildren(node("p", "empty", error.message));
      renderKey = "";
    }
  } finally {
    activeRefresh = false;
    if (here === version) content.setAttribute("aria-busy", "false");
    else void refresh();
  }
}

void (async () => {
  try {
    session = await request("/session");
    for (const tab of document.querySelectorAll("[data-view]")) {
      tab.hidden = tab.dataset.view !== "bugs" && !session.canSupport;
      tab.addEventListener("click", () => setView(tab.dataset.view));
    }
    setView(session.canSupport && ["private", "groups", "bugs"].includes(view) ? view : "bugs");
    setInterval(refresh, 4500);
    window.addEventListener("focus", refresh);
  } catch (error) {
    statusText.textContent = "未连接";
    content.replaceChildren(node("p", "empty", error.message));
    content.setAttribute("aria-busy", "false");
  }
})();
