(function () {
  "use strict";

  const API = "/api/v1";
  const $ = (selector, root) => (root || document).querySelector(selector);
  const $$ = (selector, root) => Array.from((root || document).querySelectorAll(selector));

  const state = {
    route: null,
    logs: {},
    stream: null,
    runFilter: { status: "", workflow: "" },
    wfTab: "structure",
    wfCache: {},
    promptCache: {},
    quickWorkflowId: null,
    logSeq: {},
  };

  const STATUS_LABEL = {
    queued: "排队中",
    running: "运行中",
    waiting_approval: "等待审批",
    succeeded: "成功",
    failed: "失败",
    cancelled: "已取消",
    ready: "就绪",
    pending: "处理中",
  };
  const NODE_LABEL = {
    start: "入口",
    end: "出口",
    llm: "模型",
    rag: "检索",
    tool: "工具",
    router: "路由",
    template: "模板",
    approval: "审批",
  };
  const CATEGORY_LABEL = {
    model: "模型调用",
    tool: "工具",
    retrieval: "检索",
    template: "模板或变量",
    timeout: "超时",
    validation: "校验",
    approval: "审批",
    internal: "内部错误",
  };

  // ---------- utilities ----------

  function esc(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function shortId(id) {
    return id ? String(id).slice(0, 8) : "—";
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function fmtMs(ms) {
    if (ms === null || ms === undefined) return "—";
    if (ms < 1000) return ms + " ms";
    return (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + " s";
  }

  function fmtNum(value) {
    if (value === null || value === undefined) return "—";
    return Number(value).toLocaleString("zh-CN");
  }

  function fmtCost(value) {
    if (!value) return "$0";
    return "$" + Number(value).toFixed(value < 0.01 ? 4 : 2);
  }

  function fmtPct(value) {
    if (value === null || value === undefined) return "—";
    return (Number(value) * 100).toFixed(value >= 0.995 ? 0 : 1) + "%";
  }

  function themeMode() {
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function syncThemeUi() {
    const mode = themeMode();
    const toggle = $("#theme-toggle");
    if (toggle) toggle.textContent = mode === "dark" ? "浅色模式" : "深色模式";
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = mode === "dark" ? "#0F172A" : "#F7F8FA";
  }

  function statusBadge(status) {
    return `<span class="status ${esc(status)}"><span class="dot"></span>${esc(STATUS_LABEL[status] || status)}</span>`;
  }

  function jsonBlock(value, extraClass) {
    let text;
    try {
      text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    } catch (error) {
      text = String(value);
    }
    return `<pre class="code ${extraClass || ""}">${esc(text)}</pre>`;
  }

  function toast(message, kind) {
    const node = $("#toast");
    node.textContent = message;
    node.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => {
      node.className = "toast" + (kind ? " " + kind : "");
    }, 4200);
  }

  function loading() {
    $("#view").innerHTML = '<div class="loading">正在加载</div>';
  }

  function renderError(error) {
    const details = error.payload && error.payload.error ? error.payload.error.details : null;
    $("#view").innerHTML = `
      <div class="error-page">
        <div class="row-between">
          <strong>${esc(error.message || "请求失败")}</strong>
          <button class="btn small" onclick="App.refresh()">重试</button>
        </div>
        ${details ? `<div style="margin-top:10px">${jsonBlock(details)}</div>` : ""}
      </div>`;
  }

  function apiHeaders(extra) {
    const headers = Object.assign({}, extra || {});
    const key = localStorage.getItem("foundry.apiKey");
    if (key) headers["X-API-Key"] = key;
    return headers;
  }

  async function api(path, options) {
    const opts = options || {};
    const headers = apiHeaders({ "Content-Type": "application/json" });
    const response = await fetch(API + path, {
      method: opts.method || "GET",
      headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        data = text;
      }
    }
    if (!response.ok) {
      const message =
        data && data.error && data.error.message
          ? data.error.message
          : `请求失败 (${response.status})`;
      const err = new Error(message);
      err.status = response.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  async function apiForm(path, formData) {
    const response = await fetch(API + path, {
      method: "POST",
      headers: apiHeaders(),
      body: formData,
    });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        data = text;
      }
    }
    if (!response.ok) {
      const message =
        data && data.error && data.error.message
          ? data.error.message
          : `上传失败 (${response.status})`;
      const err = new Error(message);
      err.status = response.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  function workflowById(id) {
    return (state.workflows || []).find((item) => item.id === id);
  }

  function workflowName(id) {
    const workflow = workflowById(id);
    return workflow ? workflow.name : shortId(id);
  }

  function activeSpec(workflow) {
    if (!workflow || !workflow.versions || !workflow.versions.length) return null;
    const active = workflow.versions.find((version) => version.id === workflow.active_version_id);
    return (active || workflow.versions[workflow.versions.length - 1]).spec;
  }

  function selectedVersion(workflow, query) {
    if (!workflow || !workflow.versions || !workflow.versions.length) return null;
    const wanted = query && query.get("v");
    if (wanted) {
      const found = workflow.versions.find((version) => String(version.version) === String(wanted));
      if (found) return found;
    }
    return workflow.versions.find((version) => version.id === workflow.active_version_id) ||
      workflow.versions[workflow.versions.length - 1];
  }

  function defaultInputFor(workflow) {
    const spec = activeSpec(workflow);
    const ids = spec && spec.nodes ? spec.nodes.map((node) => node.id) : [];
    if (ids.includes("retrieve") || ids.includes("rag")) {
      return { question: "这个平台包含哪些能力？" };
    }
    if (ids.includes("router") && ids.includes("calc")) {
      return { mode: "calc", expression: "12*(3+4)" };
    }
    if (ids.includes("gate")) {
      return { content: "v0.2 发布说明" };
    }
    return { question: "你好，介绍一下你自己。" };
  }

  function nodeSummary(node) {
    const config = node.config || {};
    if (node.type === "llm") {
      const provider = (config.model && config.model.provider) || "default";
      const model = (config.model && config.model.model) || "default model";
      const prompt = config.prompt_ref ? `prompt:${config.prompt_ref.name}` : "inline prompt";
      const tools = config.tools && config.tools.length ? ` · ${config.tools.length} 个工具` : "";
      return `${provider}/${model} · ${prompt}${tools}`;
    }
    if (node.type === "rag") {
      return `top_k=${config.top_k || 5} · ${config.strategy || "hybrid"} · ${String(config.query || "").slice(0, 42)}`;
    }
    if (node.type === "tool") return `调用 ${config.tool || "?"} · 参数模板 ${Object.keys(config.arguments || {}).length} 个`;
    if (node.type === "router") {
      if (config.mode === "llm") return `模型路由 · 选项 ${(config.options || []).join(", ")}`;
      const routes = (config.rules || []).map((rule) => `${rule.when.path} ${rule.when.op} → ${rule.route}`);
      return `规则路由 · ${routes.join("；") || "默认 " + config.default_route}`;
    }
    if (node.type === "template") return String(config.template || JSON.stringify(config.mapping || {})).slice(0, 60);
    if (node.type === "approval") return String(config.title || "等待人工确认");
    return "—";
  }

  // ---------- routing ----------

  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, "");
    const [pathPart, queryPart] = raw.split("?");
    const parts = pathPart.split("/").filter(Boolean);
    return {
      name: parts[0] || "overview",
      id: parts[1] || null,
      query: new URLSearchParams(queryPart || ""),
    };
  }

  const TITLES = {
    overview: ["概览", "Agent Foundry"],
    workflows: ["工作流", "Agent Foundry / 工作流"],
    runs: ["运行与 Trace", "Agent Foundry / 运行与 Trace"],
    prompts: ["提示词", "Agent Foundry / 提示词"],
    knowledge: ["知识库", "Agent Foundry / 知识库"],
    tools: ["工具", "Agent Foundry / 工具"],
    evals: ["评测", "Agent Foundry / 评测"],
  };

  async function route() {
    closeStream();
    const parsed = parseHash();
    state.route = parsed;
    const navName = parsed.name === "workflows" || parsed.name === "runs" || parsed.name === "prompts" ||
      parsed.name === "knowledge" || parsed.name === "tools" || parsed.name === "evals"
      ? parsed.name : "overview";
    $$("#nav a").forEach((link) => link.classList.toggle("active", link.dataset.nav === navName));
    const title = TITLES[navName] || TITLES.overview;
    $("#page-title").textContent = title[0];
    $("#crumb").textContent = title[1];
    loading();
    try {
      if (parsed.name === "workflows" && parsed.id) await renderWorkflow(parsed.id, parsed.query);
      else if (parsed.name === "workflows") await renderWorkflows();
      else if (parsed.name === "runs" && parsed.id) await renderRun(parsed.id);
      else if (parsed.name === "runs") await renderRuns(parsed.query);
      else if (parsed.name === "prompts" && parsed.id) await renderPrompt(parsed.id, parsed.query);
      else if (parsed.name === "prompts") await renderPrompts();
      else if (parsed.name === "knowledge") await renderKnowledge();
      else if (parsed.name === "tools") await renderTools();
      else if (parsed.name === "evals" && parsed.id) await renderEvalRun(parsed.id);
      else if (parsed.name === "evals") await renderEvals(parsed.query);
      else await renderOverview();
    } catch (error) {
      if (error.status === 404) {
        $("#view").innerHTML = '<div class="empty"><strong>没有找到这个对象</strong>它可能已被删除，或者链接里的 ID 不正确。</div>';
      } else {
        renderError(error);
      }
    }
  }

  // ---------- overview ----------

  async function renderOverview() {
    const [stats, workflows] = await Promise.all([api("/stats"), api("/workflows")]);
    state.stats = stats;
    state.workflows = workflows;
    const knowledge = workflows.find((workflow) => workflow.name === "knowledge-answer");
    state.quickWorkflowId = knowledge ? knowledge.id : workflows.length ? workflows[0].id : null;

    let latest = null;
    if (stats.recent_runs && stats.recent_runs.length) {
      try {
        latest = await api("/runs/" + stats.recent_runs[0].id);
      } catch (error) {
        latest = null;
      }
    }

    const counts = stats.counts || {};
    const heroTrace = latest ? miniTrace(latest) : `
      <div class="hero-trace">
        <div class="hero-trace-head"><span class="hero-trace-title">还没有运行记录</span></div>
        <div class="empty" style="border:0;background:none;padding:4px 0">
          <strong>先跑一次知识问答</strong>运行后，这里会出现最近一次运行的节点耗时。
        </div>
      </div>`;

    const recentRows = (stats.recent_runs || []).map((run) => `
      <tr class="clickable" onclick="location.hash='#/runs/${esc(run.id)}'">
        <td>${statusBadge(run.status)}</td>
        <td class="name">${esc(workflowName(run.workflow_id))}<span class="sub">${esc(fmtTime(run.created_at))}</span></td>
        <td class="muted" style="max-width:360px"><span class="truncate" style="display:block">${esc(answerPreview(run))}</span></td>
        <td class="tnum">${fmtNum((run.tokens_in || 0) + (run.tokens_out || 0))}</td>
        <td class="tnum">${fmtMs(run.latency_ms)}</td>
      </tr>`).join("");

    $("#view").innerHTML = `
      <section class="hero overview-hero">
        <div>
          <h2>看清每一次 Agent<br />运行。</h2>
          <p class="lede">提示词、检索、工具调用与工作流编排都在同一张操作台上。运行、追踪、对比，不再靠猜。</p>
          <div class="hero-actions">
            <button class="btn primary" onclick="App.quickRun()" ${state.quickWorkflowId ? "" : "disabled"}>运行知识问答</button>
            <a class="btn" href="#/runs">查看运行记录</a>
            <a class="btn ghost" href="#/workflows">打开工作流</a>
          </div>
        </div>
        ${heroTrace}
      </section>

      <section class="stats">
        <div class="stat"><div class="stat-value">${fmtNum(counts.runs)}</div><div class="stat-label">累计运行</div></div>
        <div class="stat"><div class="stat-value">${fmtPct(stats.success_rate)}</div><div class="stat-label">成功率</div></div>
        <div class="stat"><div class="stat-value">${stats.avg_latency_ms ? fmtMs(stats.avg_latency_ms) : "—"}</div><div class="stat-label">平均耗时</div></div>
        <div class="stat"><div class="stat-value">${fmtCost(stats.total_cost_usd)}</div><div class="stat-label">累计成本 · ${fmtNum(stats.total_tokens)} tokens</div></div>
      </section>

      <section class="signal">
        <div class="signal-head">
          <h3>从提示词到评测的六段链路</h3>
          <span class="small dim">每一段都可以单独替换或对比</span>
        </div>
        <div class="signal-track">
          ${signalNode("提示词", counts.prompts, "版本、标签与渲染校验")}
          ${signalNode("RAG", counts.documents, "切分、向量化与混合检索")}
          ${signalNode("工具", counts.tools, "Schema 校验与调用隔离")}
          ${signalNode("编排", counts.workflows, "LangGraph 条件与人工审批")}
          ${signalNode("Trace", counts.runs, "节点耗时、Token 与失败分析")}
          ${signalNode("评测", counts.eval_runs, "数据集、指标与版本对比")}
        </div>
      </section>

      <div class="two-col">
        <section>
          <div class="section-head">
            <h2>最近的运行</h2>
            <a class="small" href="#/runs">全部运行</a>
          </div>
          ${recentRows
            ? `<div class="panel table-wrap"><table class="data"><thead><tr><th>状态</th><th>工作流</th><th>回答摘要</th><th>Tokens</th><th>耗时</th></tr></thead><tbody>${recentRows}</tbody></table></div>`
            : `<div class="empty"><strong>还没有运行</strong>从上方“运行知识问答”开始，或在工作流页面手动触发。</div>`}
        </section>
        <section>
          <div class="section-head">
            <h2>工作流</h2>
            <a class="small" href="#/workflows">全部</a>
          </div>
          <div class="stack">
            ${(workflows || []).slice(0, 4).map((workflow) => `
              <a class="wf-card" href="#/workflows/${esc(workflow.id)}" style="padding:12px 14px">
                <div class="row-between">
                  <h3 style="font-size:15px">${esc(workflow.name)}</h3>
                  <span class="tiny dim">v${workflow.versions ? workflow.versions.length : 1}</span>
                </div>
                <p style="min-height:0;margin-top:3px">${esc(workflow.description || "未填写描述")}</p>
              </a>`).join("") || '<div class="empty">还没有工作流。</div>'}
          </div>
        </section>
      </div>`;
  }

  function signalNode(name, count, note) {
    return `<div class="signal-node">
      <div class="signal-name">${esc(name)}</div>
      <div class="signal-count">${fmtNum(count || 0)}</div>
      <div class="signal-note">${esc(note)}</div>
    </div>`;
  }

  function miniTrace(run) {
    const steps = (run.steps || []).slice(0, 6);
    let rows = "";
    let start = 0;
    let span = 1;
    if (steps.length) {
      const starts = steps.map((step) => new Date(step.started_at).getTime());
      const ends = steps.map((step) => {
        const s = new Date(step.started_at).getTime();
        return step.finished_at ? new Date(step.finished_at).getTime() : s + (step.duration_ms || 0);
      });
      start = Math.min.apply(null, starts);
      span = Math.max(1, Math.max.apply(null, ends) - start);
    }
    rows = steps.map((step) => {
      const stepStart = new Date(step.started_at).getTime();
      const left = Math.max(0, ((stepStart - start) / span) * 100);
      const width = Math.max(3, ((step.duration_ms || 0) / span) * 100);
      return `<div class="mini-row">
        <span class="mini-label" title="${esc(step.node_id)}">${esc(step.node_id)}</span>
        <span class="mini-track"><span class="mini-fill ${esc(step.status)}" style="left:${left}%;width:${width}%"></span></span>
        <span class="mini-ms">${fmtMs(step.duration_ms)}</span>
      </div>`;
    }).join("");
    return `<div class="hero-trace ${run.status === "running" ? "hero-running" : ""}">
      <div class="hero-trace-head">
        <span class="hero-trace-title">最近一次运行 · ${statusBadge(run.status)}</span>
        <a class="hero-trace-id" href="#/runs/${esc(run.id)}">${esc(shortId(run.id))}</a>
      </div>
      <div class="trace-mini">${rows || '<div class="small dim">该运行没有节点记录。</div>'}</div>
      <div class="row-between" style="margin-top:12px">
        <span class="tiny dim">${esc(workflowName(run.workflow_id))}</span>
        <span class="tiny dim">${fmtMs(run.latency_ms)} · ${fmtNum((run.tokens_in || 0) + (run.tokens_out || 0))} tokens</span>
      </div>
    </div>`;
  }

  function answerPreview(run) {
    if (run.output && run.output.answer) return String(run.output.answer);
    if (run.error && run.error.message) return run.error.message;
    return "—";
  }

  // ---------- workflows ----------

  async function renderWorkflows() {
    const workflows = await api("/workflows");
    state.workflows = workflows;
    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">每个工作流是一个带版本的图。运行会锁定版本，改动不会影响历史 Trace。</p>
        </div>
        <div class="btn-row">
          <button class="btn primary" onclick="App.openNewWorkflow()">新建工作流</button>
        </div>
      </div>
      <div class="cards">
        ${workflows.map((workflow) => {
          const versions = workflow.versions || [];
          const active = versions.find((version) => version.id === workflow.active_version_id);
          return `<a class="wf-card" href="#/workflows/${esc(workflow.id)}">
            <div class="row-between">
              <h3>${esc(workflow.name)}</h3>
              <span class="tiny dim">${versions.length} 个版本</span>
            </div>
            <p>${esc(workflow.description || "未填写描述")}</p>
            <div class="tags">${(workflow.tags || []).map((tag) => `<span class="tag">${esc(tag)}</span>`).join("")}</div>
            <div class="wf-card-foot">
              <span>${active ? "生产版本 v" + active.version : "未设置生产版本"}</span>
              <span>${esc(fmtTime(workflow.updated_at))}</span>
            </div>
          </a>`;
        }).join("") || '<div class="empty"><strong>还没有工作流</strong>新建一个，或运行 seed 命令加载示例。</div>'}
        <button type="button" class="wf-card" onclick="App.openNewWorkflow()" style="border-style:dashed;background:transparent;text-align:left;cursor:pointer">
          <h3 style="color:var(--primary-text)">新建工作流</h3>
          <p>从 start 与 end 节点开始，搭一条自己的链路。</p>
          <div class="wf-card-foot"><span>打开定义编辑器</span><span>→</span></div>
        </button>
      </div>`;
  }

  async function renderWorkflow(id, query) {
    const workflow = await api("/workflows/" + id);
    state.wfCache[id] = workflow;
    const version = selectedVersion(workflow, query);
    if (!version) throw new Error("工作流没有版本");
    const tab = state.wfTab || "structure";
    const spec = version.spec;
    const nodes = spec.nodes || [];
    const edges = spec.edges || [];
    const active = version.id === workflow.active_version_id;

    $("#view").innerHTML = `
      <div class="page-head">
        <div>
          <div class="row small dim" style="margin-bottom:6px">
            <a href="#/workflows">工作流</a><span>/</span><span>${esc(workflow.name)}</span>
          </div>
          <h2>${esc(workflow.name)}</h2>
          <p class="desc">${esc(workflow.description || "未填写描述")}</p>
          <div class="tags" style="margin-top:10px">${(workflow.tags || []).map((tag) => `<span class="tag">${esc(tag)}</span>`).join("")}</div>
        </div>
        <div class="btn-row">
          <button class="btn primary" onclick="App.openRunModal('${esc(workflow.id)}', ${version.version})">运行此版本</button>
          <button class="btn" onclick="App.openWorkflowDiff('${esc(workflow.id)}')">版本对比</button>
        </div>
      </div>

      <div class="meta-grid">
        <div class="meta-item"><div class="k">版本</div><div class="v mono">v${version.version}${active ? " · 生产" : ""}</div></div>
        <div class="meta-item"><div class="k">节点</div><div class="v">${nodes.length}</div></div>
        <div class="meta-item"><div class="k">边</div><div class="v">${edges.length}</div></div>
        <div class="meta-item"><div class="k">入口</div><div class="v mono">${esc(spec.entry || "—")}</div></div>
        <div class="meta-item"><div class="k">递归上限</div><div class="v">${esc(spec.recursion_limit || 25)}</div></div>
        <div class="meta-item"><div class="k">更新时间</div><div class="v">${esc(fmtTime(version.created_at))}</div></div>
      </div>

      <div class="tabs">
        <button class="${tab === "structure" ? "active" : ""}" onclick="App.setWfTab('${esc(workflow.id)}','structure')">结构与版本</button>
        <button class="${tab === "definition" ? "active" : ""}" onclick="App.setWfTab('${esc(workflow.id)}','definition')">JSON 定义</button>
      </div>

      ${tab === "definition"
        ? definitionView(workflow, version)
        : `<div class="two-col" style="margin-top:0">
            <section class="panel">
              <div class="panel-head"><span class="panel-title">执行结构</span><span class="tiny dim">按定义顺序展示</span></div>
              <div class="panel-body">
                <div class="flow">
                  ${nodes.map((node, index) => `
                    <div class="flow-node">
                      <span class="flow-index">${String(index + 1).padStart(2, "0")}</span>
                      <div class="flow-body">
                        <h4>${esc(node.name || node.id)} <span class="node-id">${esc(node.id)}</span>
                          <span class="flow-type ${["rag", "tool"].includes(node.type) ? "observe" : ""}">${esc(NODE_LABEL[node.type] || node.type)}</span>
                        </h4>
                        <p>${esc(nodeSummary(node))}</p>
                      </div>
                      ${node.timeout_s ? `<span class="tiny dim">${node.timeout_s}s</span>` : '<span class="tiny dim">—</span>'}
                    </div>`).join("")}
                </div>
                <div class="edge-list">
                  <div class="small dim" style="margin-bottom:4px">边</div>
                  ${edges.map((edge) => `
                    <div class="edge-row">
                      <span class="mono">${esc(edge.source)}</span><span>→</span><span class="mono">${esc(edge.target)}</span>
                      ${edge.when ? `<span class="edge-route">route=${esc(Array.isArray(edge.when.route) ? edge.when.route.join("/") : edge.when.route)}</span>` : '<span class="tiny dim">always</span>'}
                    </div>`).join("") || '<div class="small dim">没有显式边。</div>'}
                </div>
              </div>
            </section>
            <section class="panel">
              <div class="panel-head"><span class="panel-title">版本</span><span class="tiny dim">${workflow.versions.length} 个</span></div>
              <div class="panel-body versions">
                ${workflow.versions.slice().reverse().map((item) => `
                  <div class="version-row">
                    <div>
                      <span class="vnum">v${item.version}</span>
                      ${item.id === workflow.active_version_id ? '<span class="tag" style="margin-left:6px">生产</span>' : ""}
                      <div class="tiny dim" style="margin-top:2px">${esc(item.notes || "无版本说明")}</div>
                      <div class="tiny dim">${esc(fmtTime(item.created_at))}</div>
                    </div>
                    <div class="btn-row">
                      <a class="btn small ghost" href="#/workflows/${esc(workflow.id)}?v=${item.version}">查看</a>
                      ${item.id !== workflow.active_version_id
                        ? `<button class="btn small" onclick="App.activateWorkflowVersion('${esc(workflow.id)}', ${item.version})">设为生产</button>`
                        : ""}
                    </div>
                  </div>`).join("")}
              </div>
            </section>
          </div>`}`;
  }

  function definitionView(workflow, version) {
    return `<section class="panel">
      <div class="panel-head">
        <span class="panel-title">WorkflowSpec · v${version.version}</span>
        <div class="btn-row">
          <button class="btn small" onclick="App.validateEditor('${esc(workflow.id)}')">验证</button>
          <button class="btn small primary" onclick="App.saveWorkflowVersion('${esc(workflow.id)}')">保存为新版本</button>
        </div>
      </div>
      <div class="panel-body">
        <div class="field">
          <label for="spec-editor">工作流定义（JSON）</label>
          <textarea id="spec-editor" style="min-height:420px" spellcheck="false">${esc(JSON.stringify(version.spec, null, 2))}</textarea>
          <span class="hint">保存会创建 v${workflow.versions.length + 1}，不会修改或删除历史版本。</span>
        </div>
        <div class="field">
          <label for="spec-notes">版本说明</label>
          <input id="spec-notes" placeholder="例如：更严格的引用提示词" />
        </div>
        <div id="spec-report"></div>
      </div>
    </section>`;
  }

  // ---------- runs ----------

  async function renderRuns(query) {
    const [page, workflows] = await Promise.all([api("/runs?limit=100"), api("/workflows")]);
    state.workflows = workflows;
    if (query && query.get("workflow")) state.runFilter.workflow = query.get("workflow");
    if (query && query.get("status")) state.runFilter.status = query.get("status");
    const filter = state.runFilter;
    const runs = (page.items || []).filter((run) =>
      (!filter.status || run.status === filter.status) &&
      (!filter.workflow || run.workflow_id === filter.workflow));

    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">运行记录锁定工作流版本，节点级 Trace 与事件流可回放。等待审批的运行可以从这里恢复。</p>
        </div>
      </div>
      <div class="panel" style="margin-bottom:14px">
        <div class="panel-body row" style="gap:18px;flex-wrap:wrap">
          <div class="field" style="margin:0;min-width:150px">
            <label for="run-status-filter">状态</label>
            <select id="run-status-filter" onchange="App.applyRunFilter()">
              ${["", "queued", "running", "waiting_approval", "succeeded", "failed", "cancelled"].map((value) =>
                `<option value="${value}" ${filter.status === value ? "selected" : ""}>${value ? STATUS_LABEL[value] : "全部状态"}</option>`).join("")}
            </select>
          </div>
          <div class="field" style="margin:0;min-width:220px">
            <label for="run-workflow-filter">工作流</label>
            <select id="run-workflow-filter" onchange="App.applyRunFilter()">
              <option value="">全部工作流</option>
              ${workflows.map((workflow) => `<option value="${esc(workflow.id)}" ${filter.workflow === workflow.id ? "selected" : ""}>${esc(workflow.name)}</option>`).join("")}
            </select>
          </div>
          <div class="spacer"></div>
          <span class="small dim">共 ${runs.length} 条</span>
        </div>
      </div>
      <div class="panel table-wrap">
        <table class="data">
          <thead><tr><th>状态</th><th>工作流</th><th>回答摘要</th><th>Tokens</th><th>成本</th><th>耗时</th><th>创建时间</th></tr></thead>
          <tbody>
            ${runs.map((run) => `
              <tr class="clickable" onclick="location.hash='#/runs/${esc(run.id)}'">
                <td>${statusBadge(run.status)}</td>
                <td class="name">${esc(workflowName(run.workflow_id))}<span class="sub mono">${esc(shortId(run.id))}</span></td>
                <td class="muted" style="max-width:420px"><span class="truncate" style="display:block">${esc(answerPreview(run))}</span></td>
                <td class="tnum">${fmtNum((run.tokens_in || 0) + (run.tokens_out || 0))}</td>
                <td class="tnum">${fmtCost(run.cost_usd)}</td>
                <td class="tnum">${fmtMs(run.latency_ms)}</td>
                <td class="tnum">${esc(fmtTime(run.created_at))}</td>
              </tr>`).join("") || '<tr><td colspan="7" class="muted">没有匹配的运行。</td></tr>'}
          </tbody>
        </table>
      </div>`;
  }

  async function renderRun(id) {
    const run = await api("/runs/" + id);
    state.runCache = run;
    state.logs[id] = [];
    state.logSeq[id] = 0;
    $("#view").innerHTML = runPage(run);
    streamRun(id);
  }

  function runPage(run) {
    const logs = state.logs[run.id] || [];
    const active = ["queued", "running", "waiting_approval"].includes(run.status);
    const pending = run.pending && run.pending.type === "approval" ? run.pending : null;
    const payload = pending && pending.payload && pending.payload[0] ? pending.payload[0] : null;
    return `
      <div class="page-head">
        <div>
          <div class="row small dim" style="margin-bottom:6px">
            <a href="#/runs">运行</a><span>/</span><span class="mono">${esc(shortId(run.id))}</span>
          </div>
          <h2 class="run-status-line">${statusBadge(run.status)}
            <span style="font-size:22px">${esc(run.workflow_name || workflowName(run.workflow_id))}</span>
            ${run.workflow_version ? `<span class="tag">v${run.workflow_version}</span>` : ""}
          </h2>
          <p class="desc">运行 ID <span class="mono">${esc(run.id)}</span></p>
        </div>
        <div class="btn-row">
          ${active ? `<button class="btn danger" onclick="App.cancelRun('${esc(run.id)}')">取消运行</button>` : ""}
          <button class="btn" onclick="App.copy('${esc(run.id)}')">复制 ID</button>
        </div>
      </div>

      <div class="meta-grid">
        <div class="meta-item"><div class="k">工作流</div><div class="v">${esc(run.workflow_name || "—")}</div></div>
        <div class="meta-item"><div class="k">版本</div><div class="v mono">${run.workflow_version ? "v" + run.workflow_version : "—"}</div></div>
        <div class="meta-item"><div class="k">耗时</div><div class="v">${fmtMs(run.latency_ms)}</div></div>
        <div class="meta-item"><div class="k">Tokens</div><div class="v">${fmtNum(run.tokens_in)} 输入 / ${fmtNum(run.tokens_out)} 输出</div></div>
        <div class="meta-item"><div class="k">成本</div><div class="v">${fmtCost(run.cost_usd)}</div></div>
        <div class="meta-item"><div class="k">创建</div><div class="v">${esc(fmtTime(run.created_at))}</div></div>
        <div class="meta-item"><div class="k">会话</div><div class="v mono">${esc(run.session_id || "—")}</div></div>
        <div class="meta-item"><div class="k">来源</div><div class="v">${esc(run.origin || "api")}</div></div>
      </div>

      ${pending ? `<div class="approval-panel">
        <h3>${esc(payload && payload.title ? payload.title : "等待人工审批")}</h3>
        <p>${esc(payload && payload.description ? payload.description : "该运行在审批节点暂停，批准后会从检查点继续。")}</p>
        <div class="btn-row" style="margin-top:12px">
          <button class="btn primary" onclick="App.resumeRun('${esc(run.id)}', true)">批准并继续</button>
          <button class="btn danger" onclick="App.resumeRun('${esc(run.id)}', false)">拒绝</button>
        </div>
      </div>` : ""}

      ${run.error ? `<div class="notice error" style="margin:16px 0">
        <strong>${esc(CATEGORY_LABEL[run.error.category] || run.error.category || "运行失败")}</strong>
        <div class="small" style="margin-top:4px">${esc(run.error.message || "")}</div>
        ${run.error.hint ? `<div class="tiny dim" style="margin-top:6px">${esc(run.error.hint)}</div>` : ""}
      </div>` : ""}

      ${run.output && run.output.answer ? `<section class="panel" style="margin-top:18px">
        <div class="panel-head"><span class="panel-title">输出</span><span class="tiny dim">${esc(run.workflow_name || "")}</span></div>
        <div class="panel-body"><div class="answer">${esc(run.output.answer)}</div></div>
      </section>` : ""}

      <section class="panel trace-panel">
        <div class="panel-head"><span class="panel-title">Trace</span><span class="tiny dim">${(run.steps || []).length} 个步骤 · 点击右侧查看输入输出</span></div>
        <div class="panel-body">
          ${traceList(run)}
        </div>
      </section>

      ${run.analysis ? `<section class="panel" style="margin-top:18px">
        <div class="panel-head"><span class="panel-title">运行分析</span><span class="tiny dim">${run.analysis.retry_count} 次重试</span></div>
        <div class="panel-body">
          <div class="row" style="gap:22px;flex-wrap:wrap;margin-bottom:8px">
            <span class="small muted">步骤 ${run.analysis.step_count}</span>
            <span class="small muted">平均 ${fmtMs(run.analysis.avg_step_ms)}</span>
            <span class="small muted">总 tokens ${fmtNum(run.analysis.total_tokens)}</span>
            ${run.analysis.slowest_node ? `<span class="small muted">最慢 ${esc(run.analysis.slowest_node.node_id)} ${fmtMs(run.analysis.slowest_node.duration_ms)}</span>` : ""}
          </div>
          ${(run.analysis.recommendations || []).length
            ? `<ul class="small" style="margin:6px 0 0;padding-left:18px;color:var(--muted)">${run.analysis.recommendations.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`
            : '<p class="small dim">没有需要处理的建议。</p>'}
        </div>
      </section>` : ""}

      <section class="panel" style="margin-top:18px">
        <div class="panel-head"><span class="panel-title">事件流</span><span class="tiny dim">${active ? "实时连接中" : "已结束"}</span></div>
        <div class="panel-body" style="padding:0">
          <pre class="console ${["queued", "running"].includes(run.status) ? "live" : ""}" id="live-console" style="border:0;height:230px">${consoleHtml(run.id)}</pre>
        </div>
      </section>`;
  }

  function traceList(run) {
    const steps = run.steps || [];
    if (!steps.length) return '<div class="small dim">还没有步骤记录。</div>';
    const starts = steps.map((step) => new Date(step.started_at).getTime());
    const ends = steps.map((step) => {
      const start = new Date(step.started_at).getTime();
      return step.finished_at ? new Date(step.finished_at).getTime() : start + (step.duration_ms || 0);
    });
    const origin = Math.min.apply(null, starts);
    const span = Math.max(1, Math.max.apply(null, ends) - origin);
    return `<div class="trace-head"><span>节点</span><span>耗时分布</span><span style="text-align:right">Tokens / 详情</span></div>
      ${steps.map((step) => {
        const start = new Date(step.started_at).getTime();
        const left = Math.max(0, ((start - origin) / span) * 100);
        const width = Math.max(2, ((step.duration_ms || 0) / span) * 100);
        const tokens = (step.tokens_in || 0) + (step.tokens_out || 0);
        return `<div class="trace-row">
          <div class="trace-node">
            <div class="nid"><span class="seq">#${step.seq}</span>${esc(step.node_id)}${step.attempt > 1 ? ` <span class="tag">第 ${step.attempt} 次</span>` : ""}</div>
            <div class="ntype">${esc(NODE_LABEL[step.node_type] || step.node_type)} · ${esc(STATUS_LABEL[step.status] || step.status)}</div>
          </div>
          <div class="trace-track"><span class="trace-bar ${esc(step.status)}" style="left:${left}%;width:${width}%"></span></div>
          <div class="trace-meta">
            <span>${fmtMs(step.duration_ms)}</span><span>${fmtNum(tokens)} tk</span>
            <button class="trace-more" onclick="App.toggleStep('${esc(step.id)}')">详情</button>
          </div>
        </div>
        <div class="trace-detail" id="step-${esc(step.id)}">
          ${step.error ? `<div class="notice error" style="margin:8px 0"><strong>${esc(step.error.category || "错误")}</strong><div class="small">${esc(step.error.message || "")}</div></div>` : ""}
          <pre class="code">${esc(JSON.stringify({ input: step.input, output: step.output, error: step.error, detail: step.detail }, null, 2))}</pre>
        </div>`;
      }).join("")}`;
  }

  // ---------- live events ----------

  function closeStream() {
    if (state.stream && state.stream.controller) {
      state.stream.controller.abort();
    }
    state.stream = null;
  }

  function pushLog(runId, entry) {
    const item = typeof entry === "string" ? { text: entry, kind: "info" } : entry;
    if (!item || !item.text) return;
    if (!state.logs[runId]) state.logs[runId] = [];
    const logs = state.logs[runId];
    const last = logs[logs.length - 1];
    if (item.kind === "token" && last && last.kind === "token") {
      last.text += item.text;
    } else {
      logs.push({ text: item.text, kind: item.kind || "info" });
    }
    if (logs.length > 900) logs.splice(0, logs.length - 900);
  }

  function consoleHtml(runId) {
    return (state.logs[runId] || []).map((entry) =>
      `<span class="log-${esc(entry.kind || "info")}">${esc(entry.text)}</span>`
    ).join("");
  }

  function paintConsole(runId) {
    const node = $("#live-console");
    if (!node) return;
    node.innerHTML = consoleHtml(runId);
    node.scrollTop = node.scrollHeight;
  }

  function appendToken(runId, text) {
    if (!text) return;
    const node = $("#live-console");
    const logs = state.logs[runId] || [];
    const last = logs[logs.length - 1];
    if (!node || !last || last.kind !== "token") {
      paintConsole(runId);
      return;
    }
    let span = node.lastElementChild;
    if (!span || !span.classList.contains("log-token")) {
      span = document.createElement("span");
      span.className = "log-token";
      node.appendChild(span);
    }
    span.textContent += text;
    node.scrollTop = node.scrollHeight;
  }

  function logLine(text, kind) {
    const time = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    return { text: `[${time}] ${text}\n`, kind: kind || "info" };
  }

  function handleRunEvent(runId, event) {
    const data = event.data || {};
    if (event.seq) {
      if (event.seq <= (state.logSeq[runId] || 0)) return;
      state.logSeq[runId] = event.seq;
    }
    if (event.type === "token") {
      pushLog(runId, { text: data.text || "", kind: "token" });
      appendToken(runId, data.text || "");
      return;
    }
    if (event.type === "node.started") {
      pushLog(runId, logLine(`▶ ${data.node_id} (${data.node_type || ""}) 开始`, "info"));
    } else if (event.type === "node.finished") {
      pushLog(runId, logLine(`✓ ${data.node_id} 完成，${fmtMs(data.duration_ms)}，${fmtNum((data.tokens_in || 0) + (data.tokens_out || 0))} tokens`, "success"));
    } else if (event.type === "node.failed") {
      pushLog(runId, logLine(`✕ ${data.node_id} 失败：${data.error ? data.error.message : ""}`, "error"));
    } else if (event.type === "node.waiting_approval") {
      pushLog(runId, logLine(`⏸ ${data.node_id} 等待审批`, "warning"));
    } else if (event.type === "run.started" || event.type === "run.resumed") {
      pushLog(runId, logLine(event.type === "run.resumed" ? "▶ 已恢复运行" : "▶ 运行开始", "info"));
    } else if (event.type === "run.waiting_approval") {
      pushLog(runId, logLine("⏸ 运行在审批节点暂停", "warning"));
      scheduleRunRefresh(runId, true);
    } else if (event.type === "run.succeeded") {
      pushLog(runId, logLine(`✓ 运行成功，总耗时 ${fmtMs(data.latency_ms)}`, "success"));
      scheduleRunRefresh(runId, true);
    } else if (event.type === "run.failed") {
      pushLog(runId, logLine(`✕ 运行失败：${data.error ? data.error.message : ""}`, "error"));
      scheduleRunRefresh(runId, true);
    } else if (event.type === "run.cancelled") {
      pushLog(runId, logLine("■ 运行已取消", "warning"));
      scheduleRunRefresh(runId, true);
    } else if (event.type === "run.snapshot") {
      pushLog(runId, logLine(`运行快照：${data.snapshot && data.snapshot.run ? data.snapshot.run.status : ""}`, "system"));
    } else if (event.type === "stream.end") {
      pushLog(runId, logLine("— 事件流结束 —", "system"));
      paintConsole(runId);
      closeStream();
      scheduleRunRefresh(runId, true);
      return;
    }
    paintConsole(runId);
    if (event.type.startsWith("node.") || event.type.startsWith("run.")) {
      scheduleRunRefresh(runId, false);
    }
  }

  let refreshTimer = null;
  let refreshRunId = null;
  function scheduleRunRefresh(runId, immediate) {
    refreshRunId = runId;
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      const current = state.route;
      if (!current || current.name !== "runs" || current.id !== refreshRunId) return;
      api("/runs/" + refreshRunId).then((run) => {
        if (state.route && state.route.name === "runs" && state.route.id === run.id) {
          $("#view").innerHTML = runPage(run);
        }
      }).catch(() => {});
    }, immediate ? 60 : 420);
  }

  async function streamRun(runId) {
    closeStream();
    const controller = new AbortController();
    state.stream = { runId, controller };
    try {
      const response = await fetch(`${API}/runs/${runId}/events`, {
        headers: apiHeaders(),
        signal: controller.signal,
      });
      if (!response.ok) {
        const text = await response.text();
        let message = `事件流连接失败 (${response.status})`;
        try {
          const parsed = JSON.parse(text);
          if (parsed.error && parsed.error.message) message = parsed.error.message;
        } catch (error) { /* ignore */ }
        throw new Error(message);
      }
      if (!response.body) throw new Error("浏览器不支持流式响应");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true }).replace(/\r\n/g, "\n");
        let index;
        while ((index = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          const dataLines = block.split("\n")
            .filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5).trim());
          if (!dataLines.length) continue;
          try {
            handleRunEvent(runId, JSON.parse(dataLines.join("\n")));
          } catch (error) {
            // ignore malformed chunks
          }
        }
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        pushLog(runId, logLine(`事件流中断：${error.message}`, "error"));
        paintConsole(runId);
      }
    }
  }

  // ---------- prompts ----------

  async function renderPrompts() {
    const prompts = await api("/prompts");
    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">模板按版本管理，生产标签与工作流节点绑定。渲染前会检查变量是否齐全。</p>
        </div>
        <div class="btn-row"><button class="btn primary" onclick="App.openNewPrompt()">新建提示词</button></div>
      </div>
      <div class="cards">
        ${prompts.map((prompt) => `
          <a class="wf-card" href="#/prompts/${esc(prompt.id)}">
            <div class="row-between"><h3>${esc(prompt.name)}</h3><span class="tiny dim">${prompt.active_version_id ? "有生产版本" : "无生产版本"}</span></div>
            <p>${esc(prompt.description || "未填写描述")}</p>
            <div class="tags">${(prompt.tags || []).map((tag) => `<span class="tag">${esc(tag)}</span>`).join("")}</div>
            <div class="wf-card-foot"><span>更新于 ${esc(fmtTime(prompt.updated_at))}</span><span>查看版本</span></div>
          </a>`).join("") || '<div class="empty"><strong>还没有提示词</strong>新建一个，并给模板加上 {{变量}}。</div>'}
      </div>`;
  }

  async function renderPrompt(id, query) {
    const prompt = await api("/prompts/" + id);
    state.promptCache[id] = prompt;
    const version = selectedVersion(prompt, query) || prompt.versions[prompt.versions.length - 1];
    const isActive = version && version.id === prompt.active_version_id;
    $("#view").innerHTML = `
      <div class="page-head">
        <div>
          <div class="row small dim" style="margin-bottom:6px"><a href="#/prompts">提示词</a><span>/</span><span>${esc(prompt.name)}</span></div>
          <h2>${esc(prompt.name)}</h2>
          <p class="desc">${esc(prompt.description || "未填写描述")}</p>
          <div class="tags" style="margin-top:10px">${(prompt.tags || []).map((tag) => `<span class="tag">${esc(tag)}</span>`).join("")}</div>
        </div>
        <div class="btn-row">
          <button class="btn primary" onclick="App.openPromptVersion('${esc(prompt.id)}')">新版本</button>
          <button class="btn" onclick="App.openPromptRender('${esc(prompt.id)}')">渲染测试</button>
          <button class="btn" onclick="App.openPromptDiff('${esc(prompt.id)}')">版本对比</button>
        </div>
      </div>
      <div class="two-col" style="margin-top:0">
        <section class="panel">
          <div class="panel-head">
            <span class="panel-title">v${version.version} 模板</span>
            <div class="btn-row">
              ${isActive ? '<span class="tag">生产版本</span>' : `<button class="btn small" onclick="App.activatePromptVersion('${esc(prompt.id)}', ${version.version})">设为生产</button>`}
            </div>
          </div>
          <div class="panel-body stack">
            <pre class="code tall">${esc(version.template)}</pre>
            <div class="row small dim" style="gap:16px;flex-wrap:wrap">
              <span>变量：${version.variables.map((item) => `<code>${esc(item)}</code>`).join(" ") || "无"}</span>
              <span>${esc(version.changelog || "无版本说明")}</span>
              <span>${esc(fmtTime(version.created_at))}</span>
            </div>
            ${Object.keys(version.model_defaults || {}).length ? `<div class="small dim">默认模型参数 ${jsonBlock(version.model_defaults)}</div>` : ""}
          </div>
        </section>
        <section class="panel">
          <div class="panel-head"><span class="panel-title">版本</span><span class="tiny dim">${prompt.versions.length} 个</span></div>
          <div class="panel-body versions">
            ${prompt.versions.slice().reverse().map((item) => `
              <div class="version-row">
                <div>
                  <span class="vnum">v${item.version}</span>
                  ${item.id === prompt.active_version_id ? '<span class="tag" style="margin-left:6px">生产</span>' : ""}
                  ${(item.labels || []).filter((label) => label !== "production").map((label) => `<span class="tag" style="margin-left:4px">${esc(label)}</span>`).join("")}
                  <div class="tiny dim" style="margin-top:2px">${esc(item.changelog || "无版本说明")}</div>
                </div>
                <a class="btn small ghost" href="#/prompts/${esc(prompt.id)}?v=${item.version}">查看</a>
              </div>`).join("")}
          </div>
        </section>
      </div>`;
  }

  // ---------- knowledge ----------

  async function renderKnowledge() {
    const [documents, stats] = await Promise.all([api("/documents"), api("/rag/stats")]);
    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">${fmtNum(stats.documents)} 篇文档，${fmtNum(stats.chunks)} 个片段。当前向量：${esc(stats.embedding_provider)} / ${stats.embedding_dim} 维 / ${esc(stats.vector_backend)}。</p>
        </div>
      </div>
      <div class="two-col" style="margin-top:0">
        <section class="panel">
          <div class="panel-head"><span class="panel-title">导入文档</span><span class="tiny dim">UTF-8 文本或 Markdown</span></div>
          <div class="panel-body">
            <div class="field-row">
              <div class="field">
                <label for="doc-title">标题</label>
                <input id="doc-title" placeholder="例如：平台能力总览" />
              </div>
              <div class="field">
                <label for="doc-file">文本文件</label>
                <input id="doc-file" type="file" accept=".txt,.md,.markdown,.json,.csv,.log,.yaml,.yml" />
              </div>
            </div>
            <div class="field">
              <label for="doc-content">或直接粘贴内容</label>
              <textarea id="doc-content" placeholder="支持 Markdown 标题，切分时会保留章节信息。"></textarea>
            </div>
            <div class="btn-row">
              <button class="btn primary" onclick="App.uploadDocument()">上传文件</button>
              <button class="btn" onclick="App.importText()">导入粘贴内容</button>
            </div>
          </div>
        </section>
        <section class="panel">
          <div class="panel-head"><span class="panel-title">检索测试</span><span class="tiny dim">混合排序</span></div>
          <div class="panel-body">
            <div class="field">
              <label for="rag-query">问题或关键词</label>
              <input id="rag-query" placeholder="工作流如何支持人工审批？" onkeydown="if(event.key==='Enter'){App.searchDocuments()}" />
            </div>
            <div class="btn-row"><button class="btn primary" onclick="App.searchDocuments()">检索</button></div>
            <div id="rag-results" style="margin-top:14px"></div>
          </div>
        </section>
      </div>
      <section class="section">
        <div class="section-head"><h2>文档</h2><span class="small dim">删除文档会同时移除其向量片段</span></div>
        <div class="panel table-wrap">
          <table class="data">
            <thead><tr><th>标题</th><th>来源</th><th>片段</th><th>状态</th><th>创建时间</th><th></th></tr></thead>
            <tbody>
              ${documents.map((doc) => `
                <tr>
                  <td class="name">${esc(doc.title)}<span class="sub mono">${esc(doc.id.slice(0, 8))}</span></td>
                  <td class="muted">${esc(doc.source || "—")}</td>
                  <td class="tnum">${doc.chunk_count}</td>
                  <td>${statusBadge(doc.status)}</td>
                  <td class="tnum">${esc(fmtTime(doc.created_at))}</td>
                  <td><button class="link danger" onclick="App.deleteDocument('${esc(doc.id)}')">删除</button></td>
                </tr>`).join("") || '<tr><td colspan="6" class="muted">还没有文档。</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>`;
  }

  async function searchDocuments() {
    const input = $("#rag-query");
    const box = $("#rag-results");
    if (!input || !box) return;
    const query = input.value.trim();
    if (!query) return;
    box.innerHTML = '<div class="small dim">检索中…</div>';
    try {
      const result = await api("/rag/search", { method: "POST", body: { query, top_k: 5 } });
      box.innerHTML = result.hits.length
        ? result.hits.map((hit, index) => `
          <div class="dataset-row">
            <div class="row-between">
              <strong class="small">${index + 1}. ${esc(hit.title)} <span class="dim">· 片段 ${hit.position}</span></strong>
              <span class="tiny mono">${hit.score.toFixed(3)}</span>
            </div>
            <p class="small muted" style="margin-top:4px">${esc(hit.content.slice(0, 260))}${hit.content.length > 260 ? "…" : ""}</p>
          </div>`).join("")
        : '<div class="small dim">没有命中片段。</div>';
    } catch (error) {
      box.innerHTML = `<div class="notice error small">${esc(error.message)}</div>`;
    }
  }

  // ---------- tools ----------

  async function renderTools() {
    const [tools, builtins] = await Promise.all([api("/tools"), api("/tools/builtins")]);
    state.builtins = builtins;
    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">工具使用 JSON Schema 校验参数；HTTP 工具必须命中域名白名单，并阻止私有网络地址。</p>
        </div>
        <div class="btn-row"><button class="btn primary" onclick="App.openNewTool()">新建工具</button></div>
      </div>
      <div class="cards">
        ${tools.map((tool) => `
          <article class="wf-card">
            <div class="row-between">
              <h3>${esc(tool.name)}</h3>
              <span class="tag">${tool.kind === "builtin" ? "内置" : "HTTP"}</span>
            </div>
            <p>${esc(tool.description || "未填写描述")}</p>
            <div class="small dim">参数：${Object.keys((tool.input_schema && tool.input_schema.properties) || {}).join(", ") || "无"}</div>
            <div class="wf-card-foot">
              <span>${tool.enabled ? "已启用" : "已停用"} · ${fmtMs(tool.timeout_s * 1000)}</span>
              <div class="btn-row">
                <button class="btn small" onclick="App.openInvokeTool('${esc(tool.name)}')">调用测试</button>
                <button class="btn small ghost" onclick="App.showToolConfig('${esc(tool.name)}')">配置</button>
              </div>
            </div>
          </article>`).join("") || '<div class="empty"><strong>还没有工具</strong>启动时会自动注册 calculator 与 current_time。</div>'}
      </div>
    `;
  }

  // ---------- evals ----------

  async function renderEvals(query) {
    const [datasets, evalRuns, workflows] = await Promise.all([
      api("/evals/datasets"),
      api("/evals/runs?limit=100"),
      api("/workflows"),
    ]);
    state.datasets = datasets;
    state.evalRuns = evalRuns;
    state.workflows = workflows;
    $("#view").innerHTML = `
      <div class="page-head" style="margin-bottom:16px">
        <div>
          <p class="desc">用固定数据集运行工作流版本，比较一次改动是否真的更好。规则指标之外也支持 LLM 评审。</p>
        </div>
        <div class="btn-row">
          <button class="btn" onclick="App.openNewDataset()">新建数据集</button>
          <button class="btn primary" onclick="App.openNewEval()" ${datasets.length && workflows.length ? "" : "disabled"}>发起评测</button>
        </div>
      </div>

      <div class="two-col" style="margin-top:0">
        <section class="panel">
          <div class="panel-head"><span class="panel-title">数据集</span><span class="tiny dim">${datasets.length} 个</span></div>
          <div class="panel-body">
            ${datasets.map((dataset) => `
              <div class="dataset-row">
                <div class="row-between">
                  <strong>${esc(dataset.name)}</strong>
                  <div class="btn-row">
                    <span class="tag">${dataset.cases.length} 个用例</span>
                    <button class="btn small" onclick="App.openAddCases('${esc(dataset.id)}')">加用例</button>
                  </div>
                </div>
                <p class="small dim" style="margin-top:3px">${esc(dataset.description || "未填写描述")}</p>
                <details style="margin-top:6px">
                  <summary class="small muted" style="cursor:pointer">查看用例</summary>
                  <div class="case-list">
                    ${dataset.cases.map((item) => `<div class="case-item"><span class="ck">${esc(item.case_key)}</span> · ${esc((item.input && item.input.question) || JSON.stringify(item.input))} <span class="dim">期望：${esc((item.expected && item.expected.answer) || "—")}</span></div>`).join("") || '<div class="small dim">没有用例。</div>'}
                  </div>
                </details>
              </div>`).join("") || '<div class="empty"><strong>还没有数据集</strong>新建一个数据集并加入问题与期望答案。</div>'}
          </div>
        </section>
        <section class="panel">
          <div class="panel-head"><span class="panel-title">怎么评分</span></div>
          <div class="panel-body small muted stack">
            <p><strong style="color:var(--text)">contains</strong>：期望文本出现在回答中的比例，达到阈值才算通过。</p>
            <p><strong style="color:var(--text)">exact_match</strong>：忽略空白与大小写后的完整匹配。</p>
            <p><strong style="color:var(--text)">latency</strong>：运行耗时不超过上限得满分，超出后线性衰减。</p>
            <p><strong style="color:var(--text)">llm_judge</strong>：由评审模型按参考答案与评分标准给出 0–1 分。</p>
            <p class="dim">评测会为每个用例创建独立运行，因此也能查看完整 Trace。</p>
          </div>
        </section>
      </div>

      <section class="section">
        <div class="section-head"><h2>评测运行</h2><span class="small dim">点击查看逐用例结果</span></div>
        <div class="panel table-wrap">
          <table class="data">
            <thead><tr><th>状态</th><th>工作流</th><th>版本</th><th>用例</th><th>通过率</th><th>平均分</th><th>创建时间</th></tr></thead>
            <tbody>
              ${evalRuns.map((run) => {
                const overall = (run.metrics && run.metrics.overall) || {};
                return `<tr class="clickable" onclick="location.hash='#/evals/${esc(run.id)}'">
                  <td>${statusBadge(run.status)}</td>
                  <td class="name">${esc(workflowName(run.workflow_id))}<span class="sub mono">${esc(shortId(run.id))}</span></td>
                  <td class="tnum">v${esc((run.config && run.config.workflow_version) || "—")}</td>
                  <td class="tnum">${overall.cases || "—"}</td>
                  <td class="tnum">${fmtPct(overall.pass_rate)}</td>
                  <td class="tnum">${overall.mean_score !== undefined ? Number(overall.mean_score).toFixed(3) : "—"}</td>
                  <td class="tnum">${esc(fmtTime(run.created_at))}</td>
                </tr>`;
              }).join("") || '<tr><td colspan="7" class="muted">还没有评测运行。</td></tr>'}
            </tbody>
          </table>
        </div>
      </section>`;
  }

  async function renderEvalRun(id) {
    const [run, allRuns, workflows] = await Promise.all([
      api("/evals/runs/" + id),
      api("/evals/runs?limit=100"),
      api("/workflows"),
    ]);
    state.evalRuns = allRuns;
    state.workflows = workflows;
    const overall = (run.metrics && run.metrics.overall) || {};
    const metricEntries = Object.entries((run.metrics && run.metrics.metrics) || {});
    const others = allRuns.filter((item) => item.id !== id && item.status === "succeeded");
    $("#view").innerHTML = `
      <div class="page-head">
        <div>
          <div class="row small dim" style="margin-bottom:6px"><a href="#/evals">评测</a><span>/</span><span class="mono">${esc(shortId(run.id))}</span></div>
          <h2 class="run-status-line">${statusBadge(run.status)}
            <span style="font-size:21px">${esc(workflowName(run.workflow_id))}</span>
            <span class="tag">v${esc((run.config && run.config.workflow_version) || "—")}</span>
          </h2>
          <p class="desc">数据集 <span class="mono">${esc(shortId(run.dataset_id))}</span> · 发起于 ${esc(fmtTime(run.created_at))}</p>
        </div>
        <div class="btn-row">
          ${others.length ? `
            <select id="compare-candidate" class="btn" style="padding:6px 8px">
              ${others.map((item) => `<option value="${esc(item.id)}">对比 ${esc(shortId(item.id))} · ${esc(workflowName(item.workflow_id))} v${esc((item.config && item.config.workflow_version) || "?")}</option>`).join("")}
            </select>
            <button class="btn" onclick="App.compareEval('${esc(run.id)}')">与其他评测对比</button>` : ""}
        </div>
      </div>

      <div class="metric-strip">
        <div class="metric"><div class="mval">${fmtPct(overall.pass_rate)}</div><div class="mlabel">通过率</div></div>
        <div class="metric"><div class="mval">${overall.mean_score !== undefined ? Number(overall.mean_score).toFixed(3) : "—"}</div><div class="mlabel">平均得分</div></div>
        <div class="metric"><div class="mval">${run.metrics && run.metrics.latency_ms ? fmtMs(run.metrics.latency_ms.avg) : "—"}</div><div class="mlabel">平均耗时</div></div>
        <div class="metric"><div class="mval">${fmtCost(run.metrics && run.metrics.cost_usd)}</div><div class="mlabel">总成本</div></div>
        <div class="metric"><div class="mval">${overall.errors || 0}</div><div class="mlabel">执行错误</div></div>
      </div>

      ${metricEntries.length ? `<div class="row" style="gap:26px;flex-wrap:wrap;margin-bottom:18px">
        ${metricEntries.map(([name, value]) => `<div class="small"><span class="muted">${esc(name)}</span> <strong>${value.mean !== undefined ? Number(value.mean).toFixed(3) : "—"}</strong> <span class="dim">均值 · 通过 ${fmtPct(value.pass_rate)}</span></div>`).join("")}
      </div>` : ""}

      ${run.error ? `<div class="notice error" style="margin-bottom:14px">${esc(run.error.message || "评测失败")}</div>` : ""}

      <section class="panel table-wrap">
        <div class="panel-head"><span class="panel-title">逐用例结果</span><span class="tiny dim">${run.results.length} 条</span></div>
        <table class="data">
          <thead><tr><th>用例</th><th>判定</th><th>得分</th><th>输出摘要</th><th>耗时</th><th>Trace</th></tr></thead>
          <tbody>
            ${run.results.map((result) => {
              const scores = result.scores || {};
              const detail = Object.entries(scores).filter(([key]) => key !== "overall").map(([key, value]) => `${key}=${Number(value.score).toFixed(2)}`).join(" ");
              return `<tr>
                <td class="mono">${esc(result.case_key)}</td>
                <td>${result.passed ? '<span class="status succeeded"><span class="dot"></span>通过</span>' : '<span class="status failed"><span class="dot"></span>未通过</span>'}</td>
                <td class="tnum">${scores.overall ? Number(scores.overall.score).toFixed(3) : "—"}<span class="sub">${esc(detail)}</span></td>
                <td class="muted" style="max-width:420px">${esc((result.output && result.output.answer) || (result.error && result.error.message) || "—").slice(0, 220)}</td>
                <td class="tnum">${fmtMs(result.latency_ms)}</td>
                <td>${result.run_id ? `<a href="#/runs/${esc(result.run_id)}">查看</a>` : "—"}</td>
              </tr>`;
            }).join("") || '<tr><td colspan="6" class="muted">没有结果。</td></tr>'}
          </tbody>
        </table>
      </section>`;
  }

  // ---------- modals ----------

  function openModal(options) {
    const dialog = $("#modal");
    const content = $("#modal-content");
    content.innerHTML = `
      <form id="modal-form" novalidate>
        <div class="modal-head">
          <h2>${esc(options.title)}</h2>
          <button type="button" class="icon-btn" onclick="App.closeModal()" aria-label="关闭">×</button>
        </div>
        <div class="modal-body">${options.body}</div>
        <div class="modal-foot">
          <button type="button" class="btn ghost" onclick="App.closeModal()">关闭</button>
          ${options.submitLabel ? `<button type="submit" class="btn primary">${esc(options.submitLabel)}</button>` : ""}
        </div>
      </form>`;
    if (!dialog.open) dialog.showModal();
    if (options.onSubmit) {
      $("#modal-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = $("#modal-form button[type=submit]");
        if (button) button.disabled = true;
        try {
          await options.onSubmit(new FormData($("#modal-form")));
        } catch (error) {
          showModalError(error);
        } finally {
          if (button) button.disabled = false;
        }
      });
    }
  }

  function closeModal() {
    const dialog = $("#modal");
    if (dialog.open) dialog.close();
    $("#modal-content").innerHTML = "";
  }

  function showModalError(error) {
    let box = $("#modal-error");
    if (!box) {
      box = document.createElement("div");
      box.id = "modal-error";
      box.className = "modal-error";
      const foot = $("#modal-form .modal-foot");
      if (foot) foot.parentNode.insertBefore(box, foot);
    }
    const details = error.payload && error.payload.error ? error.payload.error.details : null;
    box.innerHTML = `<strong>${esc(error.message || "操作失败")}</strong>${
      details ? `<pre>${esc(JSON.stringify(details, null, 2))}</pre>` : ""
    }`;
  }

  function formValue(form, name) {
    const field = (form.elements && form.elements[name]) || document.getElementById(name);
    return field ? String(field.value || "") : "";
  }

  function parseJsonField(form, name, fallback) {
    const raw = formValue(form, name).trim();
    if (!raw) return fallback;
    try {
      return JSON.parse(raw);
    } catch (error) {
      throw new Error(`${name} 不是合法 JSON：${error.message}`);
    }
  }

  // ---------- app actions ----------

  const App = {
    refresh() {
      route();
      loadHealth();
    },
    closeModal,
    copy(text) {
      if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(() => toast("已复制", "success")).catch(() => toast("复制失败", "error"));
      } else {
        toast(text);
      }
    },
    toggleTheme() {
      const next = themeMode() === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try {
        localStorage.setItem("foundry.theme", next);
      } catch (error) { /* storage unavailable */ }
      syncThemeUi();
      toast(next === "dark" ? "已切换到深色模式" : "已切换到浅色模式", "success");
    },
    quickRun() {
      if (state.quickWorkflowId) {
        App.openRunModal(state.quickWorkflowId, null);
      } else {
        toast("还没有工作流", "error");
      }
    },
    openApiKey() {
      const current = localStorage.getItem("foundry.apiKey") || "";
      openModal({
        title: "API Key",
        body: `<div class="field"><label for="api-key">请求头 X-API-Key</label>
          <input id="api-key" value="${esc(current)}" placeholder="服务端未启用鉴权时留空" autocomplete="off" />
          <span class="hint">保存在浏览器 localStorage，仅用于当前浏览器访问本服务。</span></div>`,
        submitLabel: "保存",
        onSubmit: () => {
          const value = $("#api-key").value.trim();
          if (value) localStorage.setItem("foundry.apiKey", value);
          else localStorage.removeItem("foundry.apiKey");
          closeModal();
          toast("已保存 API Key", "success");
          loadHealth();
        },
      });
    },
    toggleStep(stepId) {
      const node = $("#step-" + stepId);
      if (node) node.classList.toggle("open");
    },
    setWfTab(id, tab) {
      state.wfTab = tab;
      const query = new URLSearchParams(state.route && state.route.query ? state.route.query.toString() : "");
      const target = `#/workflows/${id}${query.toString() ? "?" + query.toString() : ""}`;
      if (location.hash === target) renderWorkflow(id, query);
      else location.hash = target;
    },
    applyRunFilter() {
      const status = $("#run-status-filter") ? $("#run-status-filter").value : "";
      const workflow = $("#run-workflow-filter") ? $("#run-workflow-filter").value : "";
      state.runFilter = { status, workflow };
      renderRuns();
    },
    openRunModal(workflowId, version) {
      const workflow = state.wfCache[workflowId];
      const example = workflow ? defaultInputFor(workflow) : { question: "这个平台包含哪些能力？" };
      openModal({
        title: "运行工作流",
        body: `
          <div class="field"><label for="run-workflow">工作流</label>
            <input id="run-workflow" value="${esc(workflow ? workflow.name : workflowId)}" disabled /></div>
          <div class="field-row">
            <div class="field"><label for="run-version">版本</label>
              <input id="run-version" type="number" min="1" value="${version || ""}" placeholder="默认生产版本" /></div>
            <div class="field"><label for="run-session">会话 ID（可选）</label>
              <input id="run-session" placeholder="例如 demo-session" /></div>
          </div>
          <div class="field"><label for="run-input">输入 JSON</label>
            <textarea id="run-input" style="min-height:150px">${esc(JSON.stringify(example, null, 2))}</textarea>
            <span class="hint">字段会作为 input.* 注入模板，例如 {{ input.question }}。</span></div>`,
        submitLabel: "开始运行",
        onSubmit: async (form) => {
          const input = parseJsonField(form, "run-input", {});
          const versionValue = formValue(form, "run-version");
          const payload = {
            workflow_id: workflowId,
            input,
            version: versionValue ? Number(versionValue) : null,
            session_id: formValue(form, "run-session") || null,
          };
          const run = await api("/runs", { method: "POST", body: payload });
          closeModal();
          toast("运行已创建", "success");
          location.hash = `#/runs/${run.id}`;
        },
      });
    },
    resumeRun(runId, approved) {
      if (!approved && !confirm("拒绝后工作流会走 rejected 分支（如果有），确定吗？")) return;
      api(`/runs/${runId}/resume`, { method: "POST", body: { approved, note: approved ? "approved in console" : "rejected in console" } })
        .then(() => {
          toast(approved ? "已批准，继续运行" : "已拒绝", "success");
          route();
        })
        .catch((error) => toast(error.message, "error"));
    },
    cancelRun(runId) {
      if (!confirm("取消这个运行？已完成的步骤不会回滚。")) return;
      api(`/runs/${runId}/cancel`, { method: "POST" })
        .then(() => {
          toast("运行已取消", "success");
          route();
        })
        .catch((error) => toast(error.message, "error"));
    },
    openNewWorkflow() {
      const starter = {
        description: "一句话说明这个工作流做什么",
        variables: {},
        nodes: [
          { id: "start", type: "start" },
          { id: "work", type: "template", config: { template: "处理：{{ input.question }}" } },
          { id: "end", type: "end" },
        ],
        edges: [
          { source: "start", target: "work" },
          { source: "work", target: "end" },
        ],
      };
      openModal({
        title: "新建工作流",
        body: `
          <div class="field-row">
            <div class="field"><label for="wf-name">名称</label><input id="wf-name" name="wf-name" placeholder="my-flow" /></div>
            <div class="field"><label for="wf-desc">描述</label><input id="wf-desc" name="wf-desc" placeholder="可选" /></div>
          </div>
          <div class="field"><label for="wf-spec">WorkflowSpec JSON</label>
            <textarea id="wf-spec" name="wf-spec" style="min-height:280px">${esc(JSON.stringify(starter, null, 2))}</textarea></div>`,
        submitLabel: "创建",
        onSubmit: async (form) => {
          const spec = parseJsonField(form, "wf-spec", null);
          const workflow = await api("/workflows", {
            method: "POST",
            body: {
              name: formValue(form, "wf-name").trim(),
              description: formValue(form, "wf-desc").trim(),
              spec,
            },
          });
          closeModal();
          toast("工作流已创建", "success");
          location.hash = `#/workflows/${workflow.id}`;
        },
      });
    },
    validateEditor(workflowId) {
      const editor = $("#spec-editor");
      if (!editor) return;
      let spec;
      try {
        spec = JSON.parse(editor.value);
      } catch (error) {
        $("#spec-report").innerHTML = `<div class="notice error small">JSON 解析失败：${esc(error.message)}</div>`;
        return;
      }
      api("/workflows/validate", { method: "POST", body: { spec } })
        .then((report) => {
          $("#spec-report").innerHTML = `<div class="notice ${report.valid ? "info" : "error"} small">
            <strong>${report.valid ? "定义合法" : "定义有错误"}</strong>
            ${report.errors.length ? `<ul style="margin:6px 0 0;padding-left:18px">${report.errors.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>` : ""}
            ${report.warnings.length ? `<div class="dim" style="margin-top:6px">${report.warnings.map((item) => esc(item.message)).join("；")}</div>` : ""}
          </div>`;
        })
        .catch((error) => toast(error.message, "error"));
    },
    saveWorkflowVersion(workflowId) {
      const editor = $("#spec-editor");
      if (!editor) return;
      let spec;
      try {
        spec = JSON.parse(editor.value);
      } catch (error) {
        toast("JSON 解析失败：" + error.message, "error");
        return;
      }
      const notes = $("#spec-notes") ? $("#spec-notes").value : "";
      api(`/workflows/${workflowId}/versions`, {
        method: "POST",
        body: { spec, notes, activate: false },
      })
        .then((version) => {
          toast(`已保存 v${version.version}`, "success");
          location.hash = `#/workflows/${workflowId}?v=${version.version}`;
        })
        .catch((error) => toast(error.message, "error"));
    },
    activateWorkflowVersion(workflowId, version) {
      api(`/workflows/${workflowId}/versions/${version}/activate`, { method: "POST" })
        .then(() => {
          toast(`v${version} 已设为生产版本`, "success");
          route();
        })
        .catch((error) => toast(error.message, "error"));
    },
    openWorkflowDiff(workflowId) {
      const workflow = state.wfCache[workflowId];
      if (!workflow || workflow.versions.length < 2) {
        toast("至少需要两个版本才能对比", "error");
        return;
      }
      const latest = workflow.versions[workflow.versions.length - 1].version;
      openModal({
        title: "工作流版本对比",
        body: `
          <div class="field-row">
            <div class="field"><label for="diff-base">基准版本</label>
              <select id="diff-base">${workflow.versions.map((v) => `<option value="${v.version}" ${v.version === latest - 1 ? "selected" : ""}>v${v.version}</option>`).join("")}</select></div>
            <div class="field"><label for="diff-target">目标版本</label>
              <select id="diff-target">${workflow.versions.map((v) => `<option value="${v.version}" ${v.version === latest ? "selected" : ""}>v${v.version}</option>`).join("")}</select></div>
          </div>
          <div id="diff-result"></div>`,
        submitLabel: "比较",
        onSubmit: async () => {
          const base = $("#diff-base").value;
          const target = $("#diff-target").value;
          const diff = await api(`/workflows/${workflowId}/diff?base=${base}&target=${target}`);
          $("#diff-result").innerHTML = `
            <div class="small" style="margin:10px 0">
              <strong>节点变化</strong>
              ${diff.nodes.length ? `<ul style="margin:6px 0;padding-left:18px">${diff.nodes.map((node) => `<li><span class="mono">${esc(node.node_id)}</span> · ${node.kind === "added" ? "新增" : node.kind === "removed" ? "删除" : "修改"}${node.fields.length ? "：" + esc(node.fields.join(", ")) : ""}</li>`).join("")}</ul>` : '<div class="dim">没有节点变化。</div>'}
            </div>
            <div class="small" style="margin:10px 0"><strong>新增边</strong>${diff.edges_added.length ? "<br>" + diff.edges_added.map((edge) => `<code>${esc(edge)}</code>`).join("<br>") : '<span class="dim">无</span>'}</div>
            <div class="small" style="margin:10px 0"><strong>删除边</strong>${diff.edges_removed.length ? "<br>" + diff.edges_removed.map((edge) => `<code>${esc(edge)}</code>`).join("<br>") : '<span class="dim">无</span>'}</div>
            <div class="small dim">变量${diff.variables_changed ? "有变化" : "未变化"}，入口${diff.entry_changed ? "有变化" : "未变化"}。</div>`;
        },
      });
    },
    openNewPrompt() {
      openModal({
        title: "新建提示词",
        body: `
          <div class="field-row">
            <div class="field"><label for="prompt-name">名称</label><input id="prompt-name" name="prompt-name" placeholder="my-prompt" /></div>
            <div class="field"><label for="prompt-desc">描述</label><input id="prompt-desc" name="prompt-desc" placeholder="可选" /></div>
          </div>
          <div class="field"><label for="prompt-template">模板</label>
            <textarea id="prompt-template" name="prompt-template" style="min-height:200px">请根据资料回答问题。
资料：{{ context }}
问题：{{ question }}</textarea>
            <span class="hint">变量用 {{ 变量名 }} 表示，服务端会用 Jinja 沙箱渲染。</span></div>`,
        submitLabel: "创建",
        onSubmit: async (form) => {
          const prompt = await api("/prompts", {
            method: "POST",
            body: {
              name: formValue(form, "prompt-name").trim(),
              description: formValue(form, "prompt-desc").trim(),
              template: formValue(form, "prompt-template"),
              labels: ["production"],
            },
          });
          closeModal();
          toast("提示词已创建", "success");
          location.hash = `#/prompts/${prompt.id}`;
        },
      });
    },
    openPromptVersion(promptId) {
      const prompt = state.promptCache[promptId];
      const version = prompt ? prompt.versions[prompt.versions.length - 1] : null;
      openModal({
        title: "新建提示词版本",
        body: `
          <div class="field"><label for="version-template">模板</label>
            <textarea id="version-template" name="version-template" style="min-height:240px">${esc(version ? version.template : "")}</textarea></div>
          <div class="field-row">
            <div class="field"><label for="version-changelog">版本说明</label><input id="version-changelog" name="version-changelog" placeholder="这次改了什么" /></div>
            <div class="field"><label for="version-labels">标签（逗号分隔）</label><input id="version-labels" name="version-labels" value="staging" /></div>
          </div>
          <label class="checkline"><input type="checkbox" name="version-active" checked /> 创建后设为生产版本</label>`,
        submitLabel: "保存版本",
        onSubmit: async (form) => {
          const labels = formValue(form, "version-labels").split(",").map((item) => item.trim()).filter(Boolean);
          const version = await api(`/prompts/${promptId}/versions`, {
            method: "POST",
            body: {
              template: formValue(form, "version-template"),
              changelog: formValue(form, "version-changelog"),
              labels,
              activate: $("#modal-form [name=version-active]").checked,
            },
          });
          closeModal();
          toast(`已保存 v${version.version}`, "success");
          location.hash = `#/prompts/${promptId}?v=${version.version}`;
        },
      });
    },
    activatePromptVersion(promptId, version) {
      api(`/prompts/${promptId}/versions/${version}/activate`, { method: "POST" })
        .then(() => {
          toast(`v${version} 已设为生产版本`, "success");
          route();
        })
        .catch((error) => toast(error.message, "error"));
    },
    openPromptRender(promptId) {
      const prompt = state.promptCache[promptId];
      const version = prompt ? prompt.versions[prompt.versions.length - 1] : null;
      const variables = {};
      if (version) version.variables.forEach((name) => { variables[name] = ""; });
      openModal({
        title: "渲染测试",
        body: `
          <div class="field"><label for="render-version">版本</label>
            <select id="render-version" name="render-version">${prompt.versions.map((item) => `<option value="${item.version}" ${version && item.version === version.version ? "selected" : ""}>v${item.version}</option>`).join("")}</select></div>
          <div class="field"><label for="render-vars">变量 JSON</label>
            <textarea id="render-vars" name="render-vars" style="min-height:150px">${esc(JSON.stringify(variables, null, 2))}</textarea></div>
          <div class="field"><label class="checkline"><input type="checkbox" name="render-strict" checked /> 严格检查缺失变量</label></div>
          <div id="render-result"></div>`,
        submitLabel: "渲染",
        onSubmit: async (form) => {
          const payload = {
            variables: parseJsonField(form, "render-vars", {}),
            version: Number(formValue(form, "render-version")),
            strict: $("#modal-form [name=render-strict]").checked,
          };
          const result = await api(`/prompts/${promptId}/render`, { method: "POST", body: payload });
          $("#render-result").innerHTML = `
            ${result.missing_variables.length ? `<div class="notice error small" style="margin-bottom:10px">缺少变量：${esc(result.missing_variables.join(", "))}</div>` : ""}
            <pre class="code">${esc(result.text)}</pre>`;
        },
      });
    },
    openPromptDiff(promptId) {
      const prompt = state.promptCache[promptId];
      if (!prompt || prompt.versions.length < 2) {
        toast("至少需要两个版本才能对比", "error");
        return;
      }
      const latest = prompt.versions[prompt.versions.length - 1].version;
      openModal({
        title: "提示词版本对比",
        body: `
          <div class="field-row">
            <div class="field"><label for="prompt-diff-base">基准版本</label><select id="prompt-diff-base">${prompt.versions.map((v) => `<option value="${v.version}" ${v.version === latest - 1 ? "selected" : ""}>v${v.version}</option>`).join("")}</select></div>
            <div class="field"><label for="prompt-diff-target">目标版本</label><select id="prompt-diff-target">${prompt.versions.map((v) => `<option value="${v.version}" ${v.version === latest ? "selected" : ""}>v${v.version}</option>`).join("")}</select></div>
          </div>
          <div id="prompt-diff-result"></div>`,
        submitLabel: "比较",
        onSubmit: async () => {
          const base = $("#prompt-diff-base").value;
          const target = $("#prompt-diff-target").value;
          const diff = await api(`/prompts/${promptId}/diff?base=${base}&target=${target}`);
          $("#prompt-diff-result").innerHTML = `
            <div class="small muted" style="margin:8px 0">新增变量：${esc(diff.variables_added.join(", ") || "无")}；删除变量：${esc(diff.variables_removed.join(", ") || "无")}</div>
            <pre class="code">${diff.template_diff.split("\n").map((line) => {
              const color = line.startsWith("+") ? "color:var(--success-text)" : line.startsWith("-") ? "color:var(--danger-text)" : "color:var(--muted)";
              return `<span style="${color}">${esc(line)}</span>`;
            }).join("\n")}</pre>`;
        },
      });
    },
    async uploadDocument() {
      const fileInput = $("#doc-file");
      const title = $("#doc-title") ? $("#doc-title").value.trim() : "";
      if (!fileInput || !fileInput.files.length) {
        toast("先选择一个文本文件", "error");
        return;
      }
      const formData = new FormData();
      formData.append("file", fileInput.files[0]);
      if (title) formData.append("title", title);
      try {
        await apiForm("/documents/upload", formData);
        toast("文档已导入", "success");
        route();
      } catch (error) {
        toast(error.message, "error");
      }
    },
    async importText() {
      const title = $("#doc-title") ? $("#doc-title").value.trim() : "";
      const content = $("#doc-content") ? $("#doc-content").value.trim() : "";
      if (!title || !content) {
        toast("标题和内容都需要填写", "error");
        return;
      }
      try {
        await api("/documents", { method: "POST", body: { title, content } });
        toast("文档已导入", "success");
        route();
      } catch (error) {
        toast(error.message, "error");
      }
    },
    deleteDocument(id) {
      if (!confirm("删除这篇文档？它的向量片段会一起删除。")) return;
      api("/documents/" + id, { method: "DELETE" })
        .then(() => {
          toast("文档已删除", "success");
          route();
        })
        .catch((error) => toast(error.message, "error"));
    },
    searchDocuments,
    openNewTool() {
      openModal({
        title: "新建 HTTP 工具",
        body: `
          <div class="field-row">
            <div class="field"><label for="tool-name">名称</label><input id="tool-name" name="tool-name" placeholder="lookup_order" /></div>
            <div class="field"><label for="tool-timeout">超时（秒）</label><input id="tool-timeout" name="tool-timeout" type="number" value="20" min="1" max="300" /></div>
          </div>
          <div class="field"><label for="tool-desc">描述</label><input id="tool-desc" name="tool-desc" placeholder="给模型看的用途说明" /></div>
          <div class="field"><label for="tool-schema">input_schema</label><textarea id="tool-schema" name="tool-schema" style="min-height:130px">{"type":"object","properties":{"query":{"type":"string"}},"required":["query"],"additionalProperties":false}</textarea></div>
          <div class="field"><label for="tool-config">HTTP 配置</label><textarea id="tool-config" name="tool-config" style="min-height:130px">{"method":"GET","url":"https://example.com/search?q={{ query }}"}</textarea>
            <span class="hint">URL、headers、params 支持 {{ 参数名 }}；域名必须在 FOUNDRY_TOOL_HTTP_ALLOWED_HOSTS 中。内置工具由系统自动注册。</span></div>
          <div class="field"><label for="tool-risk">风险等级</label><select id="tool-risk" name="tool-risk"><option value="low">低</option><option value="medium">中</option><option value="high">高</option></select></div>`,
        submitLabel: "创建",
        onSubmit: async (form) => {
          const tool = await api("/tools", {
            method: "POST",
            body: {
              name: formValue(form, "tool-name").trim(),
              description: formValue(form, "tool-desc"),
              kind: "http",
              input_schema: parseJsonField(form, "tool-schema", { type: "object", properties: {} }),
              config: parseJsonField(form, "tool-config", {}),
              timeout_s: Number(formValue(form, "tool-timeout") || 20),
              risk: formValue(form, "tool-risk"),
            },
          });
          closeModal();
          toast(`工具 ${tool.name} 已创建`, "success");
          route();
        },
      });
    },
    openInvokeTool(name) {
      openModal({
        title: `调用 ${name}`,
        body: `<div class="field"><label for="tool-args">参数 JSON</label>
          <textarea id="tool-args" name="tool-args" style="min-height:140px">{}</textarea></div>
          <div id="tool-result"></div>`,
        submitLabel: "调用",
        onSubmit: async (form) => {
          const result = await api(`/tools/${name}/invoke`, {
            method: "POST",
            body: { arguments: parseJsonField(form, "tool-args", {}) },
          });
          $("#tool-result").innerHTML = `<div class="small dim" style="margin:10px 0">耗时 ${fmtMs(result.duration_ms)}</div><pre class="code">${esc(JSON.stringify(result.result, null, 2))}</pre>`;
        },
      });
    },
    showToolConfig(name) {
      api("/tools").then((tools) => {
        const tool = tools.find((item) => item.name === name);
        if (!tool) return;
        openModal({
          title: `工具配置 · ${name}`,
          body: `<div class="small dim" style="margin-bottom:8px">${esc(tool.description)}</div>
            <div class="small muted" style="margin:8px 0 4px">input_schema</div>${jsonBlock(tool.input_schema)}
            <div class="small muted" style="margin:12px 0 4px">config</div>${jsonBlock(tool.config)}`,
        });
      }).catch((error) => toast(error.message, "error"));
    },
    openNewDataset() {
      openModal({
        title: "新建数据集",
        body: `
          <div class="field-row">
            <div class="field"><label for="dataset-name">名称</label><input id="dataset-name" name="dataset-name" placeholder="my-qa-set" /></div>
            <div class="field"><label for="dataset-desc">描述</label><input id="dataset-desc" name="dataset-desc" placeholder="可选" /></div>
          </div>
          <div class="field"><label for="dataset-cases">用例 JSON 数组</label>
            <textarea id="dataset-cases" name="dataset-cases" style="min-height:200px">[
  {"case_key": "q1", "input": {"question": "平台有哪些能力？"}, "expected": {"answer": "RAG"}}
]</textarea>
            <span class="hint">字段：case_key、input、expected。expected.answer 用于 contains / exact_match。</span></div>`,
        submitLabel: "创建数据集",
        onSubmit: async (form) => {
          const dataset = await api("/evals/datasets", {
            method: "POST",
            body: { name: formValue(form, "dataset-name").trim(), description: formValue(form, "dataset-desc") },
          });
          const cases = parseJsonField(form, "dataset-cases", []);
          if (Array.isArray(cases) && cases.length) {
            await api(`/evals/datasets/${dataset.id}/cases`, { method: "POST", body: { cases } });
          }
          closeModal();
          toast("数据集已创建", "success");
          renderEvals();
        },
      });
    },
    openAddCases(datasetId) {
      openModal({
        title: "添加用例",
        body: `<div class="field"><label for="cases-json">用例 JSON 数组</label>
          <textarea id="cases-json" name="cases-json" style="min-height:220px">[
  {"case_key": "q-new", "input": {"question": "新问题"}, "expected": {"answer": "期望片段"}}
]</textarea></div>`,
        submitLabel: "添加",
        onSubmit: async (form) => {
          const cases = parseJsonField(form, "cases-json", []);
          await api(`/evals/datasets/${datasetId}/cases`, { method: "POST", body: { cases } });
          closeModal();
          toast("用例已添加", "success");
          renderEvals();
        },
      });
    },
    openNewEval() {
      const workflows = state.workflows || [];
      const datasets = state.datasets || [];
      openModal({
        title: "发起评测",
        body: `
          <div class="field-row">
            <div class="field"><label for="eval-dataset">数据集</label><select id="eval-dataset" name="eval-dataset">${datasets.map((item) => `<option value="${esc(item.id)}">${esc(item.name)} · ${item.cases.length} 个用例</option>`).join("")}</select></div>
            <div class="field"><label for="eval-workflow">工作流</label><select id="eval-workflow" name="eval-workflow">${workflows.map((item) => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join("")}</select></div>
          </div>
          <div class="field"><label for="eval-version">版本（留空使用生产版本）</label><input id="eval-version" name="eval-version" type="number" min="1" placeholder="可选" /></div>
          <div class="field"><label>指标</label>
            <label class="checkline"><input type="checkbox" name="metric-contains" checked /> contains（期望片段命中）</label>
            <label class="checkline"><input type="checkbox" name="metric-exact" /> exact_match（完整匹配）</label>
            <label class="checkline"><input type="checkbox" name="metric-latency" checked /> latency（60 秒内）</label>
            <label class="checkline"><input type="checkbox" name="metric-judge" /> llm_judge（评审模型）</label>
          </div>`,
        submitLabel: "开始评测",
        onSubmit: async (form) => {
          const metrics = [];
          if ($("#modal-form [name=metric-contains]").checked) metrics.push({ name: "contains", threshold: 1.0 });
          if ($("#modal-form [name=metric-exact]").checked) metrics.push({ name: "exact_match", threshold: 1.0 });
          if ($("#modal-form [name=metric-latency]").checked) metrics.push({ name: "latency", threshold: 1.0, max_ms: 60000 });
          if ($("#modal-form [name=metric-judge]").checked) metrics.push({ name: "llm_judge", threshold: 0.6 });
          if (!metrics.length) throw new Error("至少选择一个指标");
          const versionValue = formValue(form, "eval-version");
          const evalRun = await api("/evals/runs", {
            method: "POST",
            body: {
              dataset_id: formValue(form, "eval-dataset"),
              workflow_id: formValue(form, "eval-workflow"),
              version: versionValue ? Number(versionValue) : null,
              metrics,
            },
          });
          closeModal();
          toast("评测已创建", "success");
          location.hash = `#/evals/${evalRun.id}`;
        },
      });
    },
    compareEval(baseId) {
      const select = $("#compare-candidate");
      if (!select) return;
      const candidateId = select.value;
      api(`/evals/compare?base_id=${encodeURIComponent(baseId)}&candidate_id=${encodeURIComponent(candidateId)}`)
        .then((compare) => {
          const deltas = Object.entries(compare.metric_deltas || {});
          openModal({
            title: "评测对比",
            body: `
              <div class="row" style="gap:26px;margin-bottom:14px">
                <div><div class="stat-value" style="font-size:26px;color:var(--success-text)">${compare.wins}</div><div class="mlabel">新版本胜</div></div>
                <div><div class="stat-value" style="font-size:26px;color:var(--danger-text)">${compare.losses}</div><div class="mlabel">旧版本胜</div></div>
                <div><div class="stat-value" style="font-size:26px">${compare.ties}</div><div class="mlabel">持平</div></div>
              </div>
              <div class="small" style="margin-bottom:10px"><strong>指标变化（新 - 旧）</strong></div>
              <table class="data compare-table">
                <thead><tr><th>指标</th><th>差值</th></tr></thead>
                <tbody>${deltas.map(([name, value]) => `<tr><td class="mono">${esc(name)}</td><td class="tnum ${value > 0.001 ? "win" : value < -0.001 ? "loss" : "tie"}">${value > 0 ? "+" : ""}${Number(value).toFixed(4)}</td></tr>`).join("")}</tbody>
              </table>
              <div class="small" style="margin:14px 0 6px"><strong>逐用例</strong></div>
              <table class="data compare-table">
                <thead><tr><th>用例</th><th>旧</th><th>新</th><th>判定</th></tr></thead>
                <tbody>${compare.cases.map((item) => `<tr><td class="mono">${esc(item.case_key)}</td><td class="tnum">${item.base_score !== null ? Number(item.base_score).toFixed(3) : "—"}</td><td class="tnum">${item.candidate_score !== null ? Number(item.candidate_score).toFixed(3) : "—"}</td><td class="${item.verdict}">${item.verdict === "win" ? "新版本更好" : item.verdict === "loss" ? "旧版本更好" : item.verdict === "tie" ? "持平" : "无法比较"}</td></tr>`).join("")}</tbody>
              </table>`,
          });
        })
        .catch((error) => toast(error.message, "error"));
    },
  };

  // ---------- bootstrap ----------

  async function loadHealth() {
    try {
      const health = await api("/health");
      const provider = health.llm ? health.llm.default_provider : "unknown";
      const entry = health.llm && health.llm.providers ? health.llm.providers.find((item) => item.name === provider) : null;
      const configured = entry ? entry.configured : true;
      const dot = $("#provider-dot");
      const name = $("#provider-name");
      dot.className = "dot " + (health.database && health.database.ok ? (configured ? "ok" : "warn") : "err");
      name.textContent = `${provider}${configured ? "" : " · 未配置密钥"} · ${health.vector_mode || ""}`;
    } catch (error) {
      $("#provider-dot").className = "dot err";
      $("#provider-name").textContent = "无法连接 API";
    }
  }

  $("#modal").addEventListener("click", (event) => {
    if (event.target === $("#modal")) closeModal();
  });

  window.addEventListener("hashchange", route);
  window.App = App;
  syncThemeUi();
  loadHealth();
  if (!location.hash) history.replaceState(null, "", "#/overview");
  route();
})();
