import {watchActivity} from "./models/activity.mjs";
import {nodeScope, taskScope} from "./models/tasks.mjs";

function navigationQuery(scope) {
  const query = new URLSearchParams(scope);
  const home = scope.get("home") || scope.get("session");
  if (home) query.set("home", home);
  return query;
}

export function sessionUrl(scope, session) {
  const query = navigationQuery(scope);
  if (session === null) query.set("all", "1");
  else {
    query.delete("all");
    query.set("session", session);
  }
  query.delete("focus");
  query.delete("node");
  return "/?" + query.toString();
}

export function findTask(tasks, origin) {
  let task;
  if (origin.mode === "goal") {
    task = tasks.goals.find(task => task.path === origin.path);
    if (origin.node && !task?.nodes?.[origin.node]) return;
  } else if (origin.mode === "loop") {
    task = tasks.loops.find(task => task.path === origin.path);
  } else {
    task = tasks.watches.find(task => task.watch_id === origin.watch_id) ||
      tasks.linked_watches.find(task => task.watch_id === origin.watch_id);
  }
  if (task && !task.error) return task;
}

export function taskUrl(scope, origin, task, visibility) {
  const query = navigationQuery(scope);
  const session = origin.mode === "goal" ? task.thread : task.session;
  if (session) { query.set("session", session); query.delete("all"); }
  query.set("mode", origin.mode);
  query.set("view", "list");
  query.set("focus", origin.watch_id || origin.path);
  const node = origin.mode === "goal" && origin.node ? task.nodes[origin.node] : null;
  if (node) query.set("node", origin.node); else query.delete("node");
  const taskVisibility = origin.mode === "wait" ? visibility ?? watchActivity(task).scope
    : node ? nodeScope(task, node, node.status) : taskScope(task.status);
  query.set("tasks", taskVisibility);
  return "/?" + query.toString();
}

export function createSessionPicker(scope, t, getView) {
  const $ = id => document.getElementById(id);
  const home = scope.get("home") || scope.get("session");
  const selected = scope.get("all") === "1" ? null : scope.get("session") || "";
  let sessions = [];

  function link(label, session, counts) {
    const item = document.createElement("a");
    const query = new URLSearchParams(scope);
    const {mode, view, tasks} = getView();
    query.set("mode", mode);
    query.set("view", view);
    query.set("tasks", tasks);
    item.href = sessionUrl(query, session);
    if (session === selected) item.setAttribute("aria-current", "page");
    const name = document.createElement("span");
    name.textContent = label;
    item.append(name);
    if (session) item.title = session;
    if (counts) {
      const summary = document.createElement("small");
      summary.textContent = t("scope.counts", counts);
      item.append(summary);
    }
    return item;
  }

  function render() {
    $("scopeLabel").textContent = selected === null ? t("scope.all")
      : selected === home ? t("scope.current") : selected || t("scope.select");
    $("sessionToggle").title = selected || t("scope.all");
  }

  function renderOptions() {
    const query = $("sessionSearch").value.trim().toLowerCase();
    const links = [];
    if (home) links.push(link(t("scope.current"), home, sessions.find(session => session.id === home)));
    links.push(link(t("scope.all"), null));
    for (const session of sessions) {
      if (session.id !== home && session.id.toLowerCase().includes(query)) links.push(link(session.id, session.id, session));
    }
    $("sessionOptions").replaceChildren(...links);
  }

  $("sessionSearch").oninput = renderOptions;
  $("sessionPanel").addEventListener("toggle", async event => {
    if (event.newState !== "open") return;
    $("sessionError").hidden = true;
    $("sessionSearch").value = "";
    renderOptions();
    try {
      const response = await fetch("/api/sessions");
      if (!response.ok) throw Error(t("scope.loadError"));
      sessions = await response.json();
      renderOptions();
    } catch (error) {
      $("sessionError").textContent = error.message;
      $("sessionError").hidden = false;
    }
  });
  return {render};
}
