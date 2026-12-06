"use strict";

const byId = (id) => document.getElementById(id);
const labeled = new Map([
  ["adopted_observation", "采用中 · 前瞻待验"], ["existing_candidate", "历史候选"],
  ["analytical_candidate", "历史分析候选"], ["prospective_candidate", "重点前瞻候选"],
  ["naive", "持平"], ["mapped", "指数映射"], ["direct", "结算价直接预测"]
]);
const number = (v, n=0) => v === null || v === undefined || !Number.isFinite(Number(v)) ? "—" :
  Number(v).toLocaleString("zh-CN", {minimumFractionDigits:n, maximumFractionDigits:n});
const pct = (value, digits=1) => value === null || value === undefined || !Number.isFinite(value) ? "—" : number(value, digits) + "%";
const signed = (value) => value > 0 ? "+" + pct(value) : pct(value);
let source;
let familyTrial=[];

function element(tag, content, classes) {
  const node = document.createElement(tag);
  if (classes) node.className = classes;
  if (content !== undefined) node.textContent = content;
  return node;
}

function rows(table, values) {
  const body = byId(table).tBodies[0];
  body.replaceChildren(...values.map((row) => {
    const tr = element("tr");
    for (const value of row) tr.append(element("td", value));
    return tr;
  }));
}

function mini(parent, data) {
  if (!data.length) {
    byId(parent).replaceChildren(element("p", "此快照尚无可显示的结果。"));
    return;
  }
  const names = Object.keys(data[0]);
  const table = element("table");
  const head = table.createTHead().insertRow();
  names.forEach((key) => head.append(element("th", key)));
  const body = table.createTBody();
  data.forEach((row) => {
    const tr = body.insertRow();
    names.forEach((key) => tr.append(element("td", typeof row[key] === "number" ? number(row[key], 2) : row[key] ?? "—")));
  });
  byId(parent).replaceChildren(table);
}

function tile(product) {
  const wrap = element("article", undefined, "market-tile");
  const left = element("div");
  const quote = element("div", number(product.settlement), "quote");
  quote.append(element("small", " 元/吨"));
  left.append(element("strong", product.name), quote);
  const right = element("div", undefined, "suffix");
  right.append(element("div", product.contract.toUpperCase() + " · 官方结算"),
    element("div", "连续指数 " + number(product.index, 2)),
    element("span", "近 5 个交易日 " + signed(product.change_5_sessions_pct), product.change_5_sessions_pct < 0 ? "badge down" : "badge"));
  wrap.append(left,right);
  return wrap;
}

function selectModels(reset) {
  const product = byId("product").value, target = byId("target").value, select = byId("model");
  const choices = source.reference.filter((r) => r.series === product && r.target_type === target);
  if (reset) {
    const first = new Option(product === "nr" && target === "index_endpoint" ? "采用中的五期限" : "持平基线", "default");
    const keys = [...new Set(choices.map((r) => r.model_version + "|" + r.model))].sort();
    select.replaceChildren(first, ...keys.map((key) => {
      const [version, model] = key.split("|");
      return new Option(model + (version === "nr-lightgbm-core-v1" ? " · 前瞻" : ""), key);
    }));
  }
  if (select.value === "default") {
    if (product === "nr" && target === "index_endpoint") {
      return choices.filter((r) => r.status === "adopted_observation");
    }
    return choices.filter((r) => r.model === "naive:none");
  }
  return choices.filter((r) => r.model_version + "|" + r.model === select.value);
}

function draw(series, forecasts, product) {
  const canvas = byId("market-chart");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height || !series.length) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const pad = {left:60, top:17, right:22, bottom:30};
  const space = new Date("1970-01-01").getTime();
  const day = (value) => (Date.parse(value) - space) / 86400000;
  const history = series.slice(-80).map((node) => [day(node.date), node[product + "_settle"]]);
  const current = history.at(-1);
  const future = forecasts.map((node) => [day(node.due), node.reference_cny_t ?? node.direct_selected_settle_cny_t]);
  const x0 = history[0][0], x1 = future.length ? future.at(-1)[0] : current[0];
  const ys = [...history, ...future].map((node) => node[1]);
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  const delta = Math.max((y1-y0)*0.1, 50);
  y0 -= delta; y1 += delta;
  const x = (v) => pad.left + (v-x0) * (width-pad.left-pad.right)/(x1-x0);
  const y = (v) => pad.top + (y1-v) * (height-pad.top-pad.bottom)/(y1-y0);
  ctx.strokeStyle = "#e0e8ec";
  ctx.fillStyle = "#5c7282";
  ctx.font = "11px Microsoft YaHei, sans-serif";
  for (let i=0;i<=4;i++) {
    const v=y0+(y1-y0)*i/4;
    ctx.beginPath();ctx.moveTo(pad.left,y(v));ctx.lineTo(width-pad.right,y(v));ctx.stroke();
    ctx.fillText(number(v), 4, y(v)+3);
    const d=x0+(x1-x0)*i/4;
    const date=new Date(d*86400000).toISOString().slice(5,10);
    ctx.fillText(date, x(d)-13, height-11);
  }
  ctx.setLineDash([2,4]);
  ctx.beginPath();ctx.moveTo(x(current[0]), pad.top);ctx.lineTo(x(current[0]), height-pad.bottom);ctx.stroke();
  plot(history, "#263c53", []);
  plot([current,...future], "#008776", [5,4]);
  ctx.fillStyle="#008776";
  future.forEach(([d,v])=>{ctx.beginPath();ctx.arc(x(d),y(v),3,0,2*Math.PI);ctx.fill();});
  function plot(points, color, dash) {
    ctx.strokeStyle=color;ctx.lineWidth=2.3;ctx.setLineDash(dash);ctx.beginPath();
    points.forEach(([d,v], i) => i ? ctx.lineTo(x(d),y(v)) : ctx.moveTo(x(d),y(v)));
    ctx.stroke();ctx.setLineDash([]);
  }
}

function risk() {
  const chosen = source.reference.filter((r) => r.status === "adopted_observation" && r.horizon_days >= 30)
    .sort((a,b) => a.horizon_days-b.horizon_days);
  byId("risk").replaceChildren(...chosen.map((r) => {
    const row=element("div",undefined,"risk-row"), title=element("div",undefined,"risk-title");
    title.append(element("strong",r.horizon_days+" 天"),element("strong","上涨 "+pct(r.p_up*100)));
    const meter=element("div",undefined,"meter");
    meter.setAttribute("aria-hidden","true");
    [["up","p_up"],["down-segment","p_down"],["flat","p_flat"]].forEach(([c,k]) => {
      const s=element("span",undefined,c);s.style.width=(r[k]*100)+"%";meter.append(s);
    });
    row.append(title,meter,element("p", "下跌 "+pct(r.p_down*100)+" · 震荡 "+pct(r.p_flat*100)),
      element("p","风险区间 "+number(r.risk_lo_reference_cny_t)+"–"+number(r.risk_hi_reference_cny_t)+" 元/吨"));
    return row;
  }));
}

function market(reset) {
  const selected = selectModels(reset).sort((a,b) => a.horizon_days-b.horizon_days);
  rows("price-table", selected.map((r)=>[r.horizon_days+" 天",r.due,r.model,
    number(r.reference_cny_t ?? r.direct_selected_settle_cny_t), signed(r.change_pct),
    [r.p10_reference_cny_t,r.p50_reference_cny_t,r.p90_reference_cny_t].map((x)=>number(x)).join(" / "),
    labeled.get(r.status) ?? r.status]));
  byId("chart-method").textContent = byId("target").value === "selected_settlement_cny_t" ? "所选合约结算预测" : "指数映射估算";
  draw(source.market_history,selected,byId("product").value);
}

function charts() {
  if (!source?.capabilities.delivery) return;
  const product = byId("lab-product").value.toLowerCase();
  const h = Number(byId("lab-h").value), target = byId("chart-target").value;
  const select = byId("chart-family"), previous = select.value;
  const names=[...new Set(source.nested_metrics.filter((r)=>r.series===product && r.horizon_days===h &&
    r.target_type===target).map((r)=>r.family))].sort();
  select.replaceChildren(...names.map((n)=>new Option(n,n)));
  if (names.includes(previous)) select.value=previous;
  const root="/artifacts/delivery/plots/"+product+"/"+target+"/"+encodeURIComponent(select.value);
  for (const ext of ["png","svg"]) {
    byId("replay-"+ext).href=root+"/h"+h+"_replay."+ext;
    byId("latest-"+ext).href=root+"/latest."+ext;
  }
}
function lab() {
  const product = byId("lab-product").value.toLowerCase(), y=Number(byId("lab-year").value), h=Number(byId("lab-h").value);
  const points = source.price_metrics.filter((r)=>r.series===product && r.outer_year===y && r.horizon_days===h)
    .filter((r)=>r.method!=="naive" || r.family==="naive")
    .sort((a,b)=>a.mae_cny_t-b.mae_cny_t);
  rows("lab-table",points.map((r)=>[labeled.get(r.method),r.family,number(r.n),number(r.roll_cases),
    number(r.mae_cny_t,1),number(r.rmse_cny_t,1),signed(r.mae_skill_pct)]));
  charts();
  const trial=product==="nr" ? familyTrial.filter((r)=>Number(r.horizon_days)===h && Number(r.year)===y) : [];
  byId("family-trial").hidden=!trial.length;
  rows("family-table",trial.map((r)=>[r.algorithm,r.features,number(r.n),number(r.mae,2),number(r.rmse,2),
        signed(r.mae_gain_pct),signed(r.mae_vs_nr_only_pct)]));
  for (const [i, row] of [...byId("family-table").tBodies[0].rows].entries()) {
    const name=trial[i]?.algorithm;
    if (!name || name==="naive") continue;
    const link=element("a",name);
    link.href="/artifacts/multi-family/"+encodeURIComponent(name)+"_h"+h+".svg";
    row.cells[0].replaceChildren(link);
  }
}

function costs() {
  const p = Number(byId("cost-price").value), q=Number(byId("cost-volume").value), change=Number(byId("cost-change").value);
  if (!Number.isFinite(p) || !Number.isFinite(q) || !(p>0) || q<0 || change<=-100) {
    rows("cost-table",[["请输入有效参考价、数量和涨跌幅","—","—","—"]]);return;
  }
  const input = [-10,-5,0,3,5,10].map((c)=>[signed(c),p*(1+c/100)]);
  input.push(["自定义 "+signed(change),p*(1+change/100)]);
  const want = Number(byId("cost-h").value);
  const selected = source.reference.find((r) => r.status === "adopted_observation" && r.horizon_days === want);
  if (selected && selected.p50_reference_cny_t !== null) {
    const ratio = p/source.market.products.find((item)=>item.id==="nr").settlement;
    [["P10","p10_reference_cny_t"],["P50","p50_reference_cny_t"],["P90","p90_reference_cny_t"]]
      .forEach(([name,col])=>input.push(["NR "+want+" 天 "+name,selected[col]*ratio]));
  }
  rows("cost-table",input.map(([name,next])=>[name,number(next,2),number(next*q,2),number((next-p)*q,2)]));
}

function forward() {
  const counts = byId("ledger-counts");
  counts.replaceChildren(...[["待到期",source.forward.pending],["已回填",source.forward.settled]].map(([name,value])=>{
    const card=element("article",undefined,"market-tile");card.append(element("strong",name),element("div",number(value),"quote"));return card;
  }));
  const today=new Date().toLocaleDateString("sv-SE",{timeZone:"Asia/Shanghai"});
  rows("ledger-table",[...source.forward.latest].reverse().map((r)=>[r.origin,r.due,r.model,r.version,
    r.evaluation==="settled" ? "已验证" : r.due<=today ? "待行情回填" : "待验证",number(r.actual_index,2)]));
}

function activePage() {
  return [...document.querySelectorAll("nav button")].find((entry)=>"#"+entry.dataset.page===location.hash)
    ?.dataset.page ?? "overview";
}

function activate(page) {
  document.querySelectorAll("nav button").forEach((b)=>b.removeAttribute("aria-current"));
  const selected = document.querySelector('nav button[data-page="'+page+'"]');
  if (!selected) return;
  selected.setAttribute("aria-current","page");
  document.querySelectorAll(".page").forEach((el)=>{el.hidden=el.id!==page;});
  byId("page-title").textContent = selected.textContent;
  window.history.replaceState(null,"","#"+page);
  if (page==="collection") window.Collection.load().catch((error)=>byId("collection-status").textContent=error.message);
  if (source && page==="overview") requestAnimationFrame(()=>market(false));
}

async function init() {
  try {
    const response = await fetch("/api/overview", {cache:"no-store"});
    if (!response.ok) throw new Error("HTTP "+response.status);
    source=await response.json();
    document.body.dataset.anchor=source.market.observation_date;
    byId("timestamp").textContent=(source.market_age_days > 5 ? "历史快照 · " : "官方行情 · ") + source.market.observation_date;
    byId("timestamp").classList.toggle("stale", source.market_age_days > 5);
    byId("markets").replaceChildren(...source.market.products.map(tile));
    byId("quote-link").hidden=!source.capabilities.quote_template;
    byId("cost-price").value=source.market.products.find((p)=>p.id==="nr").settlement;
    byId("loading").hidden=true;
    if (source.midterm_metrics.length) {
      byId("midterm-card").hidden=false;
      mini("midterm-output",source.midterm_metrics);
    }
    if (source.recursive_chart) {
      byId("recursive-chart").src="/artifacts/model/recursive_90day.svg";
      byId("recursive-chart").hidden=false;
    }
    if (source.midterm_path.length && source.midterm_path_file) {
      byId("model-path-link").hidden=false;
      byId("model-path-link").href="/artifacts/model/"+source.midterm_path_file;
    }
    byId("factors-link").hidden=!source.external_factors.length;
    mini("factor-output",source.external_factors);
    const evidence=source.fundamental_evidence;
    const archive=evidence?.scope?.strict;
    if (archive) {
      byId("fundamental-evidence").hidden=false;
      mini("fundamental-evidence-detail",Object.entries(archive.groups).map(([group, fields])=>({
        "因素组":group,"实际回放字段":fields.join("、")," NR 行情截止":evidence.market.through,
        "该组数据可用日": [...new Set(fields.map((key)=>evidence.available?.[key]?.slice(0,10)).filter(Boolean))].sort().join("、") || "日历特征",
        "状态":"已观察历史，尚无该模型前瞻签发"})));
    }
    byId("rf-forward-evidence").hidden=!evidence?.forest;
    if (source.simulation.length) {
      byId("sim-card").hidden=false;
      mini("simulation-output",source.simulation.map((r)=>({"策略":r.policy,"交易日":r.sessions,
        "模拟总成本（元）":r.scenario_cost_cny,"较固定周期（%）":r.change_vs_fixed_pct,
        "保障率（%）":r.service_pct,"平均库存（吨）":r.average_stock_tons})));
      if (source.simulation_chart) {
        byId("policy-chart").src="/artifacts/simulation/policy_comparison.svg";
        byId("policy-chart").hidden=false;
      }
    }
    byId("ru-chart-card").hidden=!source.capabilities.delivery;
    if (!source.capabilities.current_delivery_plots) {
      byId("latest-png").textContent="归档未来趋势 PNG";
      byId("latest-svg").textContent="归档未来趋势 SVG";
    }
    if (source.calibration.length) {
      byId("calibration-card").hidden=false;
      mini("calibration-output",source.calibration.filter((r)=>r.year===2026).map((r)=>({
        "期限（天）":r.horizon_days,"方法":r.method,"样本":r.n,"覆盖率（%）":r.coverage_pct,
        "平均宽度（%）":r.width_pct,"区间分数":r.interval_score
      })));
    }
    if (source.blend_metrics?.length) {
      byId("blend-card").hidden=false;
      const names={flat:"持平",ridge:"核心岭回归",forest:"核心随机森林",lightgbm:"核心 LightGBM",
        forest_half:"随机森林 / 持平等权",tree_mix:"随机森林 / LightGBM 等权",ensemble_shrunk:"收缩融合"};
      mini("blend-output",source.blend_metrics.filter((r)=>r.year===2026 && r.frozen_candidate).map((r)=>({
        "期限":r.horizon_days+" 天","2025 冻结方案":names[r.model],"样本":r.n,
        "评价网格":r.view==="common" ? "共同起点" : "不重叠起点",
        "MAE（指数点）":r.mae,"较基准改善（%）":r.mae_gain_pct})));
    }
    if (source.factor_replay.length) {
      byId("factor-replay-card").hidden=false;
      mini("factor-replay-output",source.factor_replay);
    }
    forward();lab();costs();risk();
    activate(activePage());
    market(true);
    try {
      const models = await fetch("/api/model-board", {cache:"no-store"});
      if (models.ok) {
        const bundle = await models.json();
        familyTrial=bundle.family_trial ?? [];
        const eligible=bundle.catalog?.factor_groups ?? [];
        byId("factor-usage-card").hidden=!eligible.length;
        const useLabels={strict:"历史回测或签发输入",sensitivity:"仅滞后敏感性",pending:"暂未入模"};
        mini("factor-usage",eligible.map((r)=>({"来源或分类":r.name,"状态":useLabels[r.status],"证据":r.detail})));
        window.HomeModels.setup(bundle.board,bundle.catalog,source);
        lab();
      }
    } catch (failure) {
      console.error("Model comparison is unavailable",failure);
    }
  } catch (error) {
    byId("loading").textContent="暂时无法读取结果。请检查本地服务和快照路径。";
    console.error(error);
  }
}

document.querySelectorAll("nav button").forEach((button)=>button.addEventListener("click",()=>activate(button.dataset.page)));
window.addEventListener("hashchange",()=>{if (source) activate(activePage());});
document.querySelectorAll("[data-open-page]").forEach((button)=>button.addEventListener("click",()=>activate(button.dataset.openPage)));
byId("run-collection").addEventListener("click",window.Collection.run);
function setTheme(dark) {
  document.documentElement.dataset.theme=dark ? "dark" : "light";
  byId("theme-toggle").textContent=dark ? "浅色模式" : "深色模式";
  byId("theme-toggle").setAttribute("aria-pressed",String(dark));
  document.dispatchEvent(new Event("workbench-theme"));
}
setTheme(localStorage.getItem("rubber-workbench-theme")==="dark");
byId("theme-toggle").addEventListener("click",()=>{
  const dark=document.documentElement.dataset.theme!=="dark";
  localStorage.setItem("rubber-workbench-theme",dark ? "dark" : "light");
  setTheme(dark);
});
window.Collection.load().catch((error)=>byId("collection-status").textContent=error.message);
["product","target"].forEach((id)=>byId(id).addEventListener("change",()=>market(true)));
byId("model").addEventListener("change",()=>market(false));
["lab-product","lab-year","lab-h","chart-target","chart-family"].forEach((id)=>byId(id).addEventListener("change",lab));
["cost-price","cost-volume","cost-change","cost-h"].forEach((id)=>byId(id).addEventListener("input",costs));
byId("legacy-market-details").addEventListener("toggle",()=>{if(source) market(false);});
window.addEventListener("resize",()=>{if(source && !byId("overview").hidden) market(false);});
init();
