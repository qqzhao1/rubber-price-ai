"use strict";

window.Collection = (() => {
  const id=(name)=>document.getElementById(name);
  const statuses={ok:"成功",failed:"失败",unchanged:"无新发布",partial:"部分更新",pending:"待运行",running:"正在采集"};
  const fmt=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:3});
  const stamp=(value)=>value ? new Date(value).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}) : "—";
  function node(tag,text,classes) {
    const element=document.createElement(tag);
    if (text!==undefined) element.textContent=text;
    if (classes) element.className=classes;
    return element;
  }
  function link(label, url) {
    if (!url) return node("span","—");
    const parsed=new URL(url,location.href);
    if (!["https:","http:"].includes(parsed.protocol)) return node("span","—");
    const a=node("a",label);
    a.href=parsed.href;
    if (parsed.origin!==location.origin) { a.target="_blank";a.rel="noopener noreferrer"; }
    return a;
  }
  function table(root, titles, data) {
    const result=node("table"), head=node("thead"), labels=node("tr"), body=node("tbody");
    titles.forEach((title)=>labels.append(node("th",title)));
    head.append(labels);
    for (const fields of data) {
      const row=node("tr");
      for (const field of fields) {
        const cell=node("td");
        if (field instanceof Node) cell.append(field);
        else cell.textContent=field ?? "—";
        row.append(cell);
      }
      body.append(row);
    }
    if (!data.length) {
      const row=node("tr"), cell=node("td","暂无本地采集记录");
      cell.colSpan=titles.length;row.append(cell);body.append(row);
    }
    result.append(head,body);root.replaceChildren(result);
  }
  function eventList(events) {
    return events.length ? events.map((row)=>{
      const article=node("article");
      article.append(link(row.title,row.source),node("small",row.published_at.slice(0,10)+" · "+row.publisher+" · "+row.category));
      return article;
    }) : [node("p","当前快照无符合监测范围的事件。","small")];
  }
  function render(result) {
    id("collection-status").textContent=result.running ? "正在执行，历史快照仍可查看。" : result.updated_at
      ? "上次检查 "+stamp(result.updated_at)+" · 最新结算 "+(result.market_date ?? "待核验") : "本机尚无自动采集记录。";
    id("schedule-status").textContent=result.schedule
      ? "Windows 已登记 · "+result.schedule.times.join(" / ")+"（北京时间，本机登录时执行）"
      : "自动任务尚未登记，可用立即更新触发单次运行。";
    const jobs=result.jobs;
    table(id("collection-jobs"),["任务","状态","最近尝试","最近成功","检查规则","到期回填","说明","来源"],
      jobs.map((item)=>[item.name,statuses[item.status],stamp(item.attempt_at),stamp(item.success_at),
        item.cadence_hours ? "间隔 ≥ "+item.cadence_hours+" 小时" : item.id==="inventory" ? "新行情后" : "每次检查",
        item.id==="forward" && item.total!==null ? item.settled+" 条本次回填 / "+item.total+" 条台账" : "—",
        item.error || item.last || "—",link("原始发布页",item.source)]));
    table(id("collection-series"),["指标","频率","历史起点","观测期","最新值","可用日","缺失","用途","已采集文件"],
      result.series.map((item)=>{
        const downloads=node("span",undefined,"source-downloads");
        downloads.append(link("原始", "/sources/"+item.id+"/raw"),link("清洗后", "/sources/"+item.id+"/cleaned"));
        return [link(item.name,item.source),item.frequency,item.first,item.last,
          fmt.format(item.value)+" "+item.unit+(item.stale ? " · 超期" : ""),item.availability || "按源文件归档",
          (item.missing_pct ?? 0).toFixed(1)+"% / "+item.count+" 条",item.use,downloads];
      }));
    id("collection-events").replaceChildren(...eventList(result.events.slice(0,14)));
    const series=result.series;
    id("executive-signals").hidden=!series.length && !result.events.length;
    id("signal-status").textContent="公开指标和新闻各按原发布周期更新。";
    id("signal-strip").replaceChildren(...series.map((row)=>{
      const card=node("article",undefined,"signal-card");
      card.append(link(row.name,row.source),node("strong",fmt.format(row.value)+" "+row.unit),
        node("small",row.publisher+" · "+(row.frequency==="月" ? row.last.slice(0,7)+" 月度" : row.last)
          +(row.stale ? " · 超期" : "")));
      return card;
    }));
    id("home-events").replaceChildren(...eventList(result.events.slice(0,3)));
    id("run-collection").disabled=result.running;
  }
  async function load() {
    const response=await fetch("/api/collection",{cache:"no-store"});
    if (!response.ok) throw new Error("采集状态暂不可用");
    const result=await response.json();
    render(result);
    return result;
  }
  async function run() {
    const button=id("run-collection");
    button.disabled=true;
    const old=id("collection-status");
    old.textContent="正在启动官方数据采集。";
    try {
      const response=await fetch("/api/collection/run",{method:"POST",headers:{"X-Workbench-Action":"refresh"}});
      if (!response.ok) throw new Error("无法启动本机任务。");
      async function follow() {
        try {
          const result=await load();
          if (result.running) setTimeout(follow,2500);
          else if (result.bundle_date && result.bundle_date!==document.body.dataset.anchor) location.reload();
        } catch (failure) {
          button.disabled=false;old.textContent=failure.message;
        }
      }
      await follow();
    } catch (failure) {
      button.disabled=false;old.textContent=failure.message;
    }
  }
  return {load,run};
})();
