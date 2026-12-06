"use strict";

window.HomeModels = (() => {
  const id = (value) => document.getElementById(value);
  const roles = ["robust", "ai", "naive", "fusion"];
  const terms = [7, 14, 30, 60, 90];
  const roleNames = {robust:"稳健推荐", ai:"多因素 AI 候选", naive:"Naive 基准", fusion:"多模型融合"};
  const palette = {robust:"#146b89", ai:"#127a61", naive:"#617183", fusion:"#945a1e", focus:"#216e61"};
  const otherColors = ["#6460a4","#aa5b3e","#386ca5","#98619b","#47794e","#a8762c"];
  const available = (value) => typeof value === "number" && Number.isFinite(value);
  const num = (value, digits=0) => available(value) ? value.toLocaleString("zh-CN", {
    minimumFractionDigits: digits, maximumFractionDigits: digits}) : "待验证";
  const pct = (value, sign=false) => available(value) ? (sign && value > 0 ? "+" : "") + num(value, 2) + "%" : "待验证";
  const odds = (value) => available(value) ? num(value * 100, 1) + "%" : "待验证";
  const format = (value) => Array.isArray(value) ? value.map(format).join(" · ") :
    value && typeof value === "object" ? Object.entries(value).map(([k,v]) => k + " " + format(v)).join(" · ") :
    value === true ? "是" : value === false ? "否" : String(value ?? "待验证");
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };

  function fields(items) {
    const list = el("dl", undefined, "model-fields");
    for (const [label,value] of items) {
      const node = el("div");
      node.append(el("dt",label),el("dd",format(value)));
      list.append(node);
    }
    return list;
  }

  function quantiles(data) {
    const q=data.quantiles ?? {};
    return ["p30","p50","p70"].map((k)=>num(q[k])).join(" / ");
  }

  function bounds(data) {
    const q=data.quantiles ?? {};
    return available(q.p10) && available(q.p90) ? num(q.p10)+"–"+num(q.p90) : "待校准";
  }

  function directions(data) {
    const p=data.probabilities ?? {};
    return [p.p_up,p.p_down,p.p_flat].map(odds).join(" / ");
  }

  function latestStats(data) {
    return (data.metrics ?? []).find((r)=>r.year===2026) ?? {};
  }

  function chartArtifact(line, horizon, replay, board) {
    const row=line.forecasts[String(horizon)];
    if (!row) return null;
    if (line.id==="lightgbm90" || line.id==="ai" && horizon===90 && row.model===board.focus?.model) {
      return board.explanation ? "/artifacts/explain/"+(replay ? "h90_replay" : "latest")+".svg" : null;
    }
    if (!replay && !board.current_plots) return null;
    if (line.id==="ai" || line.id==="fusion") {
      if (!replay && line.id==="ai") {
        return "/artifacts/delivery/plots/nr/index_endpoint/"+encodeURIComponent(row.model)+"/latest.svg";
      }
      return board.portfolio_charts ? "/artifacts/candidates/plots/"+line.id+
        (replay ? "_h"+horizon : "_future")+".svg" : null;
    }
    const family=encodeURIComponent(row.model.split(":")[0]);
    if (line.id.startsWith("nested:")) {
      return "/artifacts/delivery/plots/nr/index_endpoint/"+family+(replay ? "/h"+horizon+"_replay" : "/latest")+".svg";
    }
    return "/artifacts/nr/plots/"+family+(replay ? "/nr_h"+horizon+"_replay" : "/nr_latest_forecast")+".svg";
  }

  function renderForecasts(board, term, catalog) {
    const name = (result) => result.display_name ?? catalog?.algorithms?.find((a)=>a.id===catalog?.aliases?.[result.model])?.name ?? result.model;
    id("decision-cards").replaceChildren(...roles.map((role)=>{
      const s=board.series.find((r)=>r.id===role), row=s?.forecasts[String(term)];
      const card=el("article",undefined,"decision-card role-"+role);
      card.append(el("div",roleNames[role],"decision-role"));
      if (!row) {
        card.append(el("strong","待形成同口径结果"),el("p","可用后将列示点预测与回测。","small"));
        return card;
      }
      const label=el("div",name(row),"decision-model");
      const price=el("div",num(row.value),"decision-price");
      price.append(el("small"," 元/吨"));
      const score=latestStats(row);
      card.append(label,price,el("p", pct(row.change_pct,true)+" · "+row.due,"decision-delta"));
      card.append(fields([
        ["P30 / P50 / P70",quantiles(row)],
        ["P10–P90（元/吨）",bounds(row)],
        ["上涨 / 下跌 / 震荡",directions(row)],
        ["2026 回放 MAE",num(score.mae,2)+" 指数点 · "+num(score.n)+" 次"],
        ["较 Naive 的 MAE 改善",pct(score.mae_gain_pct,true)],
        ["前瞻状态",row.forward]
      ]));
      const note = role === "robust" ? "沿用原回测采用规则" : role === "naive" ? "持平比较基准" : "研究候选 · 前瞻验收中";
      card.append(el("p",note,"reliability"));
      const archive=el("a","独立历史图","model-artifact");
      const artifact=chartArtifact(s,term,true,board);
      if (artifact) {
        archive.href=artifact;
        card.append(archive);
      }
      return card;
    }));
  }

  function allTermTable(board) {
    const body = id("all-terms").tBodies[0];
    body.replaceChildren();
    for (const h of terms) for (const role of roles) {
      const data=board.series.find((s)=>s.id===role)?.forecasts[String(h)];
      if (!data) continue;
      const metric=latestStats(data);
      const row=el("tr");
      [h+" 天",roleNames[role],data.source_config ? data.model+" · "+data.source_config : data.model,num(data.value),pct(data.change_pct,true),quantiles(data),
        bounds(data),directions(data), num(metric.mae,2)+" / "+num(metric.rmse,2),
        pct(metric.direction_pct),pct(metric.mae_gain_pct,true),data.forward].forEach((v)=>row.append(el("td",v)));
      body.append(row);
    }
  }

  function chart(canvas, actual, traces, param) {
    const dims=canvas.getBoundingClientRect(), width=dims.width, height=dims.height;
    if (width < 10 || height < 10 || !actual.length) return;
    const density=window.devicePixelRatio || 1;
    canvas.width=Math.round(width*density);
    canvas.height=Math.round(height*density);
    const ctx=canvas.getContext("2d");
    ctx.scale(density,density);
    const ms=(date)=>Date.parse(date)/86400000;
    const usable=(rows)=>rows.filter(([d,p])=>Number.isFinite(ms(d)) && available(p));
    actual=usable(actual);
    traces=traces.map((s)=>({...s,points:usable(s.points)})).filter((s)=>s.points.length);
    const bands=(param.bands ?? []).flatMap((band)=>{
      const segments=[[]];
      for (const row of band.rows) {
        const [d,low,high]=row;
        if (Number.isFinite(ms(d)) && available(low) && available(high)) segments.at(-1).push(row);
        else if (segments.at(-1).length) segments.push([]);
      }
      return segments.filter((rows)=>rows.length>1).map((rows)=>({rows,color:band.color}));
    });
    const all=[...actual,...traces.flatMap((s)=>s.points),
      ...bands.flatMap((band)=>band.rows.flatMap(([d,low,high])=>[[d,low],[d,high]]))];
    if (!all.length) return;
    const days=all.map(([d])=>ms(d)), values=all.map(([,v])=>v);
    const minDay=Math.min(...days), maxDay=Math.max(...days), bottom=height-29;
    const low=Math.min(...values), high=Math.max(...values);
    const margin=Math.max((high-low)*.09,param.replay ? .2 : 30);
    const yMin=low-margin, yMax=high+margin;
    const plotLeft=param.replay ? 48 : 60;
    const X=(date)=>plotLeft+(ms(date)-minDay)*(width-plotLeft-29)/Math.max(1,maxDay-minDay);
    const Y=(value)=>13+(yMax-value)*(bottom-13)/(yMax-yMin);
    ctx.font='11px "Microsoft YaHei", sans-serif';
    const colors = getComputedStyle(canvas);
    ctx.fillStyle=colors.getPropertyValue("--muted");
    ctx.strokeStyle=colors.getPropertyValue("--line");
    for (let tick=0;tick<=4;tick++) {
      const y=yMin+(yMax-yMin)*tick/4;
      ctx.beginPath();ctx.moveTo(plotLeft,Y(y));ctx.lineTo(width-23,Y(y));ctx.stroke();
      ctx.fillText(num(y,param.replay ? 1 : 0),4,Y(y)+3);
      const date=new Date((minDay+(maxDay-minDay)*tick/4)*86400000).toISOString();
      ctx.fillText(date.slice(5,10),X(date)-13,height-10);
    }
    for (const band of bands) {
      const polygon=[...band.rows.map(([d,low])=>[d,low]),...band.rows.toReversed().map(([d,,high])=>[d,high])];
      ctx.fillStyle=band.color;ctx.beginPath();
      polygon.forEach(([d,v],i)=>i ? ctx.lineTo(X(d),Y(v)) : ctx.moveTo(X(d),Y(v)));
      ctx.closePath();ctx.fill();
    }
    if (!param.replay) {
      ctx.strokeStyle="#b0bdc8";ctx.setLineDash([3,4]);
      ctx.beginPath();ctx.moveTo(X(param.origin),13);ctx.lineTo(X(param.origin),bottom);ctx.stroke();
    }
    plot(actual,colors.getPropertyValue("--ink"),false,2);
    for (const line of traces) {
      plot(!param.replay && line.points.length>1 ? [actual.at(-1),...line.points] : line.points,line.color,true,2);
      if (!param.replay || line.points.length===1) {
        ctx.fillStyle=line.color;
        for (const [d,v] of line.points) {
          const selected=param.highlight && ms(d)===ms(param.highlight);
          ctx.beginPath();ctx.arc(X(d),Y(v),selected ? 5.5 : 3.4,0,Math.PI*2);ctx.fill();
        }
      }
    }
    function plot(points,color,dashed,weight) {
      ctx.setLineDash(dashed ? [6,4] : []);
      ctx.strokeStyle=color;ctx.lineWidth=weight;ctx.beginPath();
      points.forEach(([d,v],i)=>i ? ctx.lineTo(X(d),Y(v)) : ctx.moveTo(X(d),Y(v)));
      ctx.stroke();
    }
    return {x:X, rows:[{label:"实际结算", points:actual},...traces]};
  }

  function compare(root, board, lab=false, market=null) {
    let horizon=60, rendered, displayed=[], observer;
    const toolbar=el("div",undefined,"compare-tools");
    const mode=el("select");
    mode.setAttribute("aria-label","趋势图类型");
    mode.add(new Option("未来预测节点","future"));
    mode.add(new Option("2026 历史回放","replay"));
    mode.value=lab ? "replay" : "future";
    const term=el("select");
    term.setAttribute("aria-label","重点预测期限");
    terms.forEach((h)=>term.add(new Option(h+" 天",String(h))));
    term.value=String(horizon);
    const product=el("select");
    product.setAttribute("aria-label","趋势品种");
    product.add(new Option("NR · 20 号胶","nr"));
    if (market?.market_history?.length) product.add(new Option("RU · 天然橡胶","ru"));
    if (!lab) toolbar.append(product);
    toolbar.append(mode,term);
    const range=el("select");
    range.setAttribute("aria-label","历史显示范围");
    [[30,"30 个交易日"],[75,"75 个交易日"],[120,"120 个交易日"]].forEach(([days,name])=>range.add(new Option(name,days)));
    range.value="75";
    const coverage=el("input");
    coverage.type="checkbox";coverage.checked=!lab;
    const bandToggle=el("label",undefined,"model-toggle");
    bandToggle.append(coverage,el("span","显示稳健区间"));
    const fullscreen=el("button","全屏","button");
    const png=el("button","PNG","button"), csv=el("button","CSV","button");
    [fullscreen,png,csv].forEach((button)=>button.type="button");
    toolbar.append(range,bandToggle,fullscreen,png,csv);
    const pick=el("div",undefined,"model-toggle-grid"), details=el("details",undefined,"chart-more");
    const extra=el("div",undefined,"model-toggle-grid");
    details.append(el("summary","选择单个算法"),extra);
    const wrapping=el("div",undefined,"chart-wrap multi-chart"), canvas=el("canvas");
    canvas.setAttribute("role","img");
    canvas.setAttribute("aria-label","NR 实际历史与多模型对比曲线");
    wrapping.append(canvas);
    const tooltip=el("div",undefined,"chart-tooltip");
    tooltip.hidden=true;
    tooltip.setAttribute("aria-hidden","true");
    wrapping.append(tooltip);
    const caption=el("p",undefined,"small");
    root.replaceChildren(toolbar,pick,details,wrapping,caption);
    const individual=el("div",undefined,"links");
    if (lab) root.append(individual);
    const chosen=new Set(["robust","ai"]);
    const lines = board.series.map((r,i)=>({...r,color:palette[r.id] ?? otherColors[i%otherColors.length]}));
    for (const line of lines) {
      if (!Object.keys(line.forecasts).length) continue;
      const input=el("input"); input.type="checkbox"; input.checked=chosen.has(line.id);
      input.addEventListener("change",()=>{if(input.checked) chosen.add(line.id); else chosen.delete(line.id); draw();});
      const label=el("label",undefined,"model-toggle");
      const swatch=el("span",undefined,"series-swatch");swatch.style.background=line.color;
      label.append(input,swatch,el("span",line.label));
      (roles.includes(line.id) ? pick : extra).append(label);
    }
    function draw() {
      const peer=product.value==="ru";
      const replay=!peer && mode.value==="replay";
      if (!lab) id("trend-title").nextElementSibling.textContent=peer
        ? "沪胶 RU · 官方历史结算与研究参考价（元/吨）"
        : "20 号胶 NR · 官方历史结算与未来参考价（元/吨）";
      canvas.setAttribute("aria-label",peer ? "RU 实际历史与未来期限节点" : "NR 实际历史与多模型对比曲线");
      mode.disabled=peer;
      term.hidden=false;
      term.setAttribute("aria-label",replay ? "历史预测周期" : "重点预测期限");
      range.disabled=replay;
      coverage.disabled=replay || peer;
      pick.hidden=peer; details.hidden=peer;
      caption.textContent=peer ? "元/吨 · RU 官方所选合约结算，虚线为持平基准与核心因子研究候选的期限节点。"
        : replay
        ? horizon+" 天到期预测 · 指数点 · 横轴为自然日到期，实际值取相应可用结算日。"
        : "元/吨 · 实线为官方所选合约结算，虚线仅连接期限节点。浅色为 P10–P90，深色为 P30–P70；缺失区间留空。";
      const traces=peer ? [["naive:","RU 持平基准",palette.naive],["core:","RU 核心因子候选",palette.ai]].map(
        ([prefix,label,color])=>({label,color,points:market.reference
          .filter((row)=>row.series==="ru" && row.target_type==="index_endpoint" && row.model.startsWith(prefix))
          .map((row)=>[row.due,row.reference_cny_t]).sort((a,b)=>a[0].localeCompare(b[0]))}))
        : lines.filter((l)=>chosen.has(l.id)).map((l)=>({label:l.label,color:l.color,points:replay
        ? l.history[String(horizon)] ?? [] : Object.values(l.forecasts).map((r)=>[r.due,r.value]).sort((a,b)=>a[0].localeCompare(b[0]))}));
      const robust=board.series.find((series)=>series.id==="robust");
      const quantileRows=Object.values(robust?.forecasts ?? {}).sort((a,b)=>a.due.localeCompare(b.due));
      const bands=coverage.checked && !replay && !peer && chosen.has("robust")
        ? [["p10","p90","rgba(40,152,186,.14)"],["p30","p70","rgba(40,152,186,.23)"]].map(([low,high,color])=>({
          rows:quantileRows.map((row)=>[row.due,row.quantiles[low],row.quantiles[high]]),color})) : [];
      const actual=peer ? market.market_history.slice(-Number(range.value)).map((row)=>[row.date,row.ru_settle])
        : replay ? board.actual_replay[String(horizon)] ?? [] : board.actual_future_context.slice(-Number(range.value));
      displayed=[{label:replay ? "历史实际指数" : "官方历史结算",points:actual},...traces];
      rendered=chart(canvas,actual,traces,
        {replay,origin:board.anchor.date,bands,highlight:replay ? null : robust?.forecasts[horizon]?.due});
      if (lab) {
        const links=[];
        for (const line of lines.filter((item)=>chosen.has(item.id))) {
          const path=chartArtifact(line,horizon,replay,board);
          if (!path) continue;
          const a=el("a",line.label+" · "+(replay ? "独立历史图" : "独立未来图"));
          a.href=path;
          links.push(a);
        }
        individual.replaceChildren(...links);
      }
    }
    mode.addEventListener("change",draw);
    product.addEventListener("change",draw);
    term.addEventListener("change",()=>{horizon=Number(term.value);draw();});
    range.addEventListener("change",draw);
    coverage.addEventListener("change",draw);
    canvas.addEventListener("pointermove",(event)=>{
      if (!rendered) return;
      const x=event.clientX-canvas.getBoundingClientRect().left;
      const availableDates=[...new Set(rendered.rows.flatMap((row)=>row.points.map(([d])=>d)))];
      const date=availableDates.reduce((nearest,item)=>
        !nearest || Math.abs(rendered.x(item)-x)<Math.abs(rendered.x(nearest)-x) ? item : nearest,null);
      if (!date) return;
      const suffix=mode.value==="replay" && product.value!=="ru" ? " 点" : " 元/吨";
      tooltip.replaceChildren(el("strong",date),...rendered.rows.flatMap((row)=>{
        const match=row.points.find(([candidate])=>candidate===date);
        return match ? [el("span",row.label+"  "+num(match[1],2)+suffix)] : [];
      }));
      tooltip.style.left=Math.min(x+10, Math.max(0, canvas.clientWidth-205))+"px";
      tooltip.hidden=false;
    });
    canvas.addEventListener("pointerleave",()=>tooltip.hidden=true);
    fullscreen.addEventListener("click",()=>document.fullscreenElement ? document.exitFullscreen() : wrapping.requestFullscreen());
    png.addEventListener("click",()=>{
      canvas.toBlob((blob)=>{if (blob) download(blob,exportName()+".png");});
    });
    csv.addEventListener("click",()=>{
      const lines=["date,series,value,unit"];
      displayed.forEach(({label,points})=>points.forEach(([d,v])=>lines.push(
        [d,'"'+label.replaceAll('"','""')+'"',v,mode.value==="replay" && product.value!=="ru" ? "index" : "CNY/t"].join(","))));
      download(new Blob(["\uFEFF"+lines.join("\n")],{type:"text/csv"}),exportName()+".csv");
    });
    function exportName() {
      const view=product.value==="ru" ? "future" : mode.value;
      return product.value.toUpperCase()+"-"+view+"-"+board.anchor.date;
    }
    function download(blob, name) {
      const url=URL.createObjectURL(blob), link=el("a");
      link.href=url;link.download=name;link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    }
    observer=new ResizeObserver(draw);
    observer.observe(wrapping);
    document.addEventListener("workbench-theme",draw);
    return (h)=>{horizon=h;term.value=String(h);draw();};
  }

  function executive(board) {
    const robust=board.series.find((series)=>series.id==="robust");
    const ai=board.series.find((series)=>series.id==="ai");
    id("executive-horizons").replaceChildren(...[30,60,90].flatMap((term)=>{
      const point=robust?.forecasts[term];
      if (!point) return [];
      const alternate=ai?.forecasts[term];
      const signal=point.change_pct > 1 ? "偏涨" : point.change_pct < -1 ? "偏跌" : "持平附近";
      const article=el("article",undefined,"executive-term");
      article.append(el("span",term+" 天 · "+point.due,"executive-date"),
        el("strong",num(point.value)+" 元/吨","executive-price"),
        el("span",signal+" "+pct(point.change_pct,true),"executive-delta"),
        el("p","主要风险区间 "+bounds(point)+" 元/吨"),
        el("p","历史误差推得的上涨概率 "+odds(point.probabilities?.p_up)),
        el("p",alternate ? "多因素候选 "+num(alternate.value)+" 元/吨（"+pct(alternate.change_pct,true)+"）" : "多因素候选待刷新"),
        el("p",point.forward));
      return [article];
    }));
    const visible=id("executive-horizons").children.length>0;
    id("executive-30-90").hidden=!visible;
    id("executive-action").textContent="近期有明确需求时，先比较供应商报价、有效期与交货期；库存覆盖和交期允许时，再评估分批锁量。10CV 实际成交价待报价校准。";
  }

  function describe(catalog) {
    const list=catalog?.algorithms;
    if (!list?.length) return;
    id("algorithm-catalog").hidden=false;
    const selector=id("algorithm-choice"), configuration=id("algorithm-config");
    selector.replaceChildren(...list.map((a)=>new Option(a.name,a.id)));
    const focusId=catalog.aliases?.lightgbm_core ?? catalog.aliases?.lightgbm;
    if (focusId && list.some((a)=>a.id===focusId)) selector.value=focusId;
    function render(reset) {
      const a=list.find((row)=>row.id===selector.value);
      if (!a) return;
      const configs=a.configurations ?? [];
      if (reset) configuration.replaceChildren(...configs.map((item,i)=>new Option(item.key,String(i))));
      configuration.disabled=!configs.length;
      const config=configs[Number(configuration.value)];
      const title=el("h3",a.name);
      const method=el("p",a.principle,"model-principle");
      const formula=el("pre",format(a.formula),"formula");
      const detail=fields([["输入",a.input],["输出",a.output],["训练",a.training],
        ["支持外因",a.supports_external],["实际外因方案",a.external_factors],["适用期限",a.horizons],
        ["优点",a.strengths],["局限",a.limitations]]);
      const sources=el("div",undefined,"links");
      for (const s of a.sources ?? []) {
        const link=el("a",s.label);link.href=s.url;link.target="_blank";link.rel="noopener noreferrer";sources.append(link);
      }
      const rules=el("div",undefined,"configuration");
      if (config) rules.append(el("h4","实际运行配置"),fields([["注册键",config.key],["超参数",config.parameters],
        ["输入字段",config.fields],["因子分类",config.factor_groups],["证据",config.evidence]]));
      const evidence=el("details",undefined,"chart-more");
      if (a.historical?.length) {
        evidence.append(el("summary","查看历史回放明细"));
        const table=el("table"), columns=[["horizon_days","期限"],["year","历史折"],["model","模型"],["config","外折参数"],
          ["n","样本"],["mae","MAE（点）"],["rmse","RMSE（点）"],["mae_gain_pct","较基准（%）"]];
        const head=table.createTHead().insertRow();
        columns.forEach(([,title])=>head.append(el("th",title)));
        const body=table.createTBody();
        for (const item of a.historical) {
          const tr=body.insertRow();
          for (const [key] of columns) {
            const value=item[key] ?? item[({mae:"mae_index",rmse:"rmse_index",mae_gain_pct:"mae_skill_pct",
                year:"outer_year",model:"family"})[key]];
            tr.append(el("td",available(value) && ["mae","rmse","mae_gain_pct"].includes(key) ? num(value,2) : format(value)));
          }
        }
        evidence.append(table);
      }
      id("algorithm-detail").replaceChildren(title,method,formula,detail,rules,sources);
      if (evidence.childNodes.length) id("algorithm-detail").append(evidence);
    }
    const audit=id("incumbent-details");
    const items=catalog.incumbents ?? [];
    for (const r of items) {
      const block=el("details",undefined,"chart-more");
      block.append(el("summary",r.horizon_days+" 天 · "+r.name+"（"+r.model+"）"),
        fields([["选择理由",r.selection_reason],["训练区间",r.training_range],["预测目标与方式", [r.target,r.method]],
          ["参数",r.parameters],["实际字段",r.fields],["实际外因",r.external_factors],
          ["MAE / RMSE（指数点）", [num(r.metrics?.mae_index,2),num(r.metrics?.rmse_index,2)]],
          ["MAPE / MASE",[pct(r.metrics?.mape_pct),num(r.metrics?.mase,2)]],
          ["较基准 MAE 改善",pct(r.mae_skill_pct,true)],["前瞻状态",r.forward]]));
      audit.append(block);
    }
    selector.addEventListener("change",()=>render(true));
    configuration.addEventListener("change",()=>render(false));
    render(true);
  }

  function spotlight(board, catalog) {
    const row=board.focus;
    const explanation=board.explanation;
    if (!row && !explanation) return;
    id("focus-card").hidden=false;
    if (!row) {
      id("focus-main").replaceChildren(el("div",num(explanation.market_reference_cny_t)+" 元/吨","spot-price"),
        el("p","历史签发起点 "+explanation.origin+" · 到期 "+explanation.due,"spot-status"));
    } else id("focus-main").replaceChildren(el("div",num(row.value)+" 元/吨","spot-price"),
      el("p","较起点 "+pct(row.change_pct,true)+" · "+row.forward,"spot-status"),
      fields([["P30 / P50 / P70",quantiles(row)],["P10–P90",bounds(row)],
        ["上涨 / 下跌 / 震荡",directions(row)],
        ["两折 MAE 改善",row.metrics.map((r)=>r.year+" "+pct(r.mae_gain_pct,true)).join(" / ")],
        ["可靠性","历史回放有增益，待真实到期验证"]]));
    const contributions=explanation?.feature_attributions ?? [];
    if (contributions.length) {
      const top=[...contributions].sort((a,b)=>Math.abs(b.contribution_log_return_pct)-Math.abs(a.contribution_log_return_pct)).slice(0,4);
      id("focus-contributions").replaceChildren(el("h3","本次预测的主要输入贡献"),
        fields(top.map((r)=>[r.label ?? r.feature,pct(r.contribution_log_return_pct,true).replace("%"," 个百分点")])),
        el("p","归因单位为对数收益贡献，反映本次模型估算。","small"));
      id("focus-contribution-link").hidden=false;
    }
    const inputs=explanation?.feature_columns ?? catalog?.candidate90?.fields;
    if (inputs) id("focus-parameters").textContent=format(inputs);
    const detail = id("focus-input-detail");
    if (explanation) {
      const historical=explanation.probability?.historical_calibration?.find((r)=>r.outer_year===2026);
      detail.append(fields([["配置",explanation.parameters],
        ["训练起点",explanation.training_first_origin+" 至 "+explanation.training_last_origin],
        ["成熟标签",explanation.training_rows],
        ["2026 经验区间覆盖",historical ? odds(historical.coverage)+" · "+historical.n+" 次" : "待验证"]]));
    }
  }

  function setup(board,catalog,market) {
    if (!board?.series?.length) return;
    id("model-decision").hidden=false;
    id("home-model-comparison").hidden=false;
    id("lab-model-comparison").hidden=false;
    const old=id("legacy-market-details");
    if(old) old.open=false;
    const setChartTerm=compare(id("home-compare"),board,false,market);
    compare(id("lab-compare"),board,true);
    let selected=60;
    const picker=id("term-pills");
    terms.forEach((h)=>{
      const button=el("button",h+" 天");button.type="button";
      button.setAttribute("aria-pressed",String(h===selected));
      button.addEventListener("click",()=>{
        selected=h;
        [...picker.children].forEach((b)=>b.setAttribute("aria-pressed",String(b===button)));
        renderForecasts(board,selected,catalog);
        setChartTerm(selected);
      });
      picker.append(button);
    });
    renderForecasts(board,selected,catalog);
    executive(board);
    allTermTable(board);
    spotlight(board,catalog);
    describe(catalog);
  }
  return {setup};
})();
