(function(){
'use strict';
var $=function(id){return document.getElementById(id);};
var form=$("calTodoForm"),dialog=$("calTodoDialog"),dayDialog=$("calDayTodoDialog"),list=$("calTodoList"),status=$("calTodoStatus"),dayFeedback=$("calDayTodoFeedback");
var analyzeBtn=$("calTodoAnalyze"),analysisPanel=$("calTodoAnalysis");
if(!form||!list){return;}
var selectedDate=(window.WBCalendar&&window.WBCalendar.getSelectedDate)?window.WBCalendar.getSelectedDate():"";
var loadedMonth="",monthItems=[],requestSeq=0,saving=false,analysisSeq=0,analysisTimer=null,currentAnalysis=null,analysisStarted=0,formOpener=null;
function get(u){return fetch(u,{credentials:"same-origin"}).then(function(r){return r.json().then(function(d){if(!r.ok||!d||d.ok!==true){throw new Error((d&&d.msg)||"读取待办失败");}return d;});});}
function post(u,b){return WBC.post(u,b,{strict:true,fail:"操作失败"});}   // 公共库 static/wb-common.js
function setStatus(text){
  var value=text||"",showDay=!!(dayDialog&&dayDialog.open&&form.hidden);
  if(status){status.textContent=value;}
  if(dayFeedback){dayFeedback.textContent=showDay?value:"";dayFeedback.classList.toggle("cal-todo-error",!!value&&showDay);}
}
function clearAnalysis(){analysisSeq++;if(analysisTimer){clearTimeout(analysisTimer);analysisTimer=null;}currentAnalysis=null;if(analysisPanel){analysisPanel.replaceChildren();analysisPanel.hidden=true;}if(analyzeBtn){analyzeBtn.disabled=false;analyzeBtn.textContent="AI 分析";}}
function loadMonth(force,quiet){
  if(!selectedDate){return;}
  var month=selectedDate.slice(0,7);
  if(!force&&loadedMonth===month){render();return;}
  var seq=++requestSeq;
  if(!quiet){list.innerHTML='<div class="meta">正在读取待办…</div>';}   // 别处改了数据时安静重读：不闪「正在读取」
  get("/api/todos?month="+encodeURIComponent(month)).then(function(d){
    if(seq!==requestSeq){return;}
    monthItems=Array.isArray(d.todos)?d.todos:[];
    loadedMonth=month;
    render();
  }).catch(function(err){
    if(seq!==requestSeq){return;}
    if(quiet&&loadedMonth===month){return;}   // 安静重读失败：留着现在的，下次变更再读
    loadedMonth="";
    list.innerHTML="";
    var msg=document.createElement("div");msg.className="meta cal-todo-error";msg.textContent=err.message||"读取失败，请稍后重试";list.appendChild(msg);
  });
}
function dateText(value){return value?value.replace(/-/g,"/"):"";}
function priorityLabel(value){return value==="high"?"高优先级":(value==="low"?"低优先级":"普通");}
function taskMeta(item,includeDate){
  var parts=[];
  if(includeDate&&item.due_date){parts.push(dateText(item.due_date)+(item.due_time?" "+item.due_time:"（全天）"));}
  else if(item.due_time){parts.push(item.due_time);}
  if(item.reminder_at){parts.push("提醒 "+item.reminder_at.replace("T"," "));}
  return parts.join(" · ");
}
function taskNode(item,includeDate){
  var row=document.createElement("div");row.className="cal-todo-item"+(item.done?" done":"");row.dataset.id=item.id;
  var check=document.createElement("input");check.className="cal-todo-check";check.type="checkbox";check.checked=!!item.done;check.setAttribute("aria-label",item.done?"标记未完成":"标记完成");
  var body=document.createElement("div");body.className="cal-todo-body";
  var title=document.createElement("div");title.className="cal-todo-title";title.textContent=item.title;
  if(item.priority&&item.priority!=="normal"){var badge=document.createElement("span");badge.className="cal-todo-priority "+item.priority;badge.textContent=priorityLabel(item.priority);title.appendChild(badge);}
  var by=typeof item.created_by==="string"?item.created_by:"",bk=by.split(":")[0];
  if(bk==="agent"||bk==="rule"||bk==="pack"){var ab=document.createElement("span");ab.className="cal-todo-agent"+(bk==="rule"?" cal-todo-rule":"");ab.textContent=bk==="agent"?"Agent 建":(bk==="rule"?"联动建":"插件建");ab.title=(bk==="agent"?"由 "+by.slice(6)+" 建的待办":(bk==="rule"?"联动规则 "+by.slice(5)+" 建的待办":"插件 "+by.slice(5)+" 建的待办"));title.appendChild(ab);}
  body.appendChild(title);
  var meta=taskMeta(item,includeDate);if(meta){var detail=document.createElement("div");detail.className="cal-todo-meta";detail.textContent=meta;body.appendChild(detail);}
  var actions=document.createElement("div");actions.className="cal-todo-item-actions";
  var edit=document.createElement("button");edit.type="button";edit.className="cal-todo-action";edit.dataset.act="edit";edit.textContent="编辑";
  var del=document.createElement("button");del.type="button";del.className="cal-todo-action delete";del.dataset.act="delete";del.textContent="删除";
  actions.appendChild(edit);actions.appendChild(del);row.appendChild(check);row.appendChild(body);row.appendChild(actions);return row;
}
function renderList(target,items,emptyText,includeDate){
  var y=target.scrollTop;   // 重画时保住列表滚动位置（别处改了数据会安静重读）
  target.replaceChildren();
  setTimeout(function(){if(target.scrollTop!==y){target.scrollTop=y;}},0);
  if(!items.length){var empty=document.createElement("div");empty.className="meta cal-todo-empty";empty.textContent=emptyText;target.appendChild(empty);return;}
  items.forEach(function(item){target.appendChild(taskNode(item,includeDate));});
}
function renderMarks(){
  var table=$("calTable");if(!table){return;}
  Array.prototype.forEach.call(table.querySelectorAll(".cal-todo-mark"),function(mark){mark.remove();});
  var counts={};monthItems.forEach(function(item){if(item.due_date&&!item.done){counts[item.due_date]=(counts[item.due_date]||0)+1;}});
  Object.keys(counts).forEach(function(day){
    var td=table.querySelector('td.cal-pick[data-d="'+String(parseInt(day.slice(-2),10))+'"]');
    if(!td){return;}
    var mark=document.createElement("span");mark.className="cal-todo-mark";mark.textContent=counts[day]>9?"9+":String(counts[day]);
    mark.title=counts[day]+" 条待办";mark.setAttribute("aria-label",mark.title);td.appendChild(mark);
  });
}
function render(){
  if(!selectedDate){return;}
  var heading=$("calTodoHeading"),dateLabel=$("calTodoDate");
  if(heading){heading.textContent="当天待办";}
  if(dateLabel){dateLabel.textContent=selectedDate;}
  var todays=monthItems.filter(function(item){return item.due_date===selectedDate;});
  renderList(list,todays,"这一天还没有待办。点「＋ 新待办」添加。",true);
  renderMarks();
  focusRender();
}
/* 全局搜索跳转（2026-11-30）：?todo=<id>&date=YYYY-MM-DD 翻到那一天、打开当天待办并高亮那一条；
   没日期的待办直接打开编辑框；只有 ?date= 就翻到那一天。用过一次就作废。 */
var focus=(function(){try{var p=new URLSearchParams(location.search),id=p.get("todo")||"",d=p.get("date")||"";
  return {id:/^[0-9a-f]{32}$/.test(id)?id:"",date:/^\d{4}-\d{2}-\d{2}$/.test(d)?d:""};}catch(e){return {id:"",date:""};}})();
function focusRender(){
  if(!focus.id||!focus.date||selectedDate!==focus.date||loadedMonth!==focus.date.slice(0,7)){return;}
  var id=focus.id;focus.id="";
  var row=list.querySelector('.cal-todo-item[data-id="'+id+'"]');
  if(!row){setStatus("要找的待办不在这一天了（可能改了日期或已删除）");openDayDialog(null);return;}
  openDayDialog(null);row.classList.add("cal-todo-hit");
  setTimeout(function(){try{row.scrollIntoView({block:"center"});}catch(e){}},30);
  setTimeout(function(){row.classList.remove("cal-todo-hit");},3000);
}
function focusStart(){
  if(focus.date&&window.WBCalendar&&window.WBCalendar.goDate&&focus.date!==selectedDate){window.WBCalendar.goDate(focus.date);return;}
  if(focus.id&&!focus.date){var id=focus.id;focus.id="";
    get("/api/todos").then(function(d){var it=(d.unplanned||[]).filter(function(x){return x.id===id;})[0];if(it){openForm(it);}else{setStatus("要找的待办已不在了");}}).catch(function(){});}
}
function openDayDialog(opener){
  if(!dayDialog){return;}
  if(opener){opener.setAttribute("tabindex","-1");opener.focus();}
  if(!dayDialog.open){if(typeof dayDialog.showModal==="function"){dayDialog.showModal();}else{dayDialog.setAttribute("open","");}}
}
function closeDayDialog(){
  if(dayDialog&&dayDialog.open){if(typeof dayDialog.close==="function"){dayDialog.close();}else{dayDialog.removeAttribute("open");}}
}
function resetForm(){
  formItem=null;if(window.WBC&&WBC.staleBar){WBC.staleBar(form,null);}
  clearAnalysis();form.reset();$("calTodoId").value="";$("calTodoDueDate").value=selectedDate||"";form.hidden=true;setStatus("");
  if(dialog&&dialog.open){if(typeof dialog.close==="function"){dialog.close();}else{dialog.removeAttribute("open");}}
  var target=formOpener;formOpener=null;
  if(target&&document.contains(target)){target.focus();}else if($("calDayTodoAdd")){$("calDayTodoAdd").focus();}
}
var formItem=null;   // 表单打开时载入的那份（别处改了同一条时比对用）
function fp(it){return it?[it.title,it.due_date,it.due_time,it.reminder_at,it.priority||"normal",!!it.done].join("\u0001"):"";}
function openForm(item){
  formItem=item?{id:item.id,title:item.title,due_date:item.due_date,due_time:item.due_time,reminder_at:item.reminder_at,priority:item.priority,done:item.done}:null;
  if(window.WBC&&WBC.staleBar){WBC.staleBar(form,null);}
  clearAnalysis();formOpener=document.activeElement;if(!formOpener||formOpener===document.body){formOpener=$("calDayTodoAdd");}
  form.hidden=false;if(dialog&&!dialog.open){if(typeof dialog.showModal==="function"){dialog.showModal();}else{dialog.setAttribute("open","");}}
  setStatus("");
  var dialogTitle=$("calTodoDialogTitle");if(dialogTitle){dialogTitle.textContent=item?"编辑日历待办":"新建日历待办";}
  $("calTodoId").value=item?item.id:"";
  $("calTodoTitle").value=item?item.title:"";
  $("calTodoDueDate").value=item?item.due_date:(selectedDate||"");
  $("calTodoDueTime").value=item?item.due_time:"";
  $("calTodoReminder").value=item?item.reminder_at:"";
  $("calTodoPriority").value=item?(item.priority||"normal"):"normal";
  $("calTodoSave").textContent=item?"保存修改":"保存待办";
  if(analyzeBtn){analyzeBtn.hidden=!!item;}
  $("calTodoTitle").focus();
}
function findTodo(id){return monthItems.filter(function(item){return item.id===id;})[0]||null;}
function onListClick(ev){
  var row=ev.target.closest&&ev.target.closest(".cal-todo-item");if(!row){return;}
  var item=findTodo(row.dataset.id);if(!item){return;}
  if(ev.target.classList.contains("cal-todo-check")){
    setStatus("");var done=!!ev.target.checked;ev.target.disabled=true;
    post("/api/todos/toggle",{id:item.id,done:done}).then(function(){loadMonth(true);}).catch(function(err){ev.target.checked=!done;ev.target.disabled=false;setStatus(err.message);});
    return;
  }
  var action=ev.target.dataset.act;
  if(action==="edit"){openForm(item);return;}
  if(action==="delete"&&window.confirm("确定删除这条待办吗？")){
    setStatus("");
    post("/api/todos/delete",{id:item.id}).then(function(){loadMonth(true);}).catch(function(err){setStatus(err.message);});
  }
}
function textNode(tag,className,text){var el=document.createElement(tag);if(className){el.className=className;}el.textContent=text||"";return el;}
function addInput(parent,labelText,type,value,maxLength){
  var label=document.createElement("label");label.appendChild(document.createTextNode(labelText));
  var input=document.createElement("input");input.type=type;input.value=value||"";if(maxLength){input.maxLength=maxLength;}label.appendChild(input);parent.appendChild(label);return input;
}
function renderAnalysis(result,seq){
  if(seq!==analysisSeq){return;}
  if(analyzeBtn){analyzeBtn.disabled=false;analyzeBtn.textContent="重新分析";}
  analysisPanel.replaceChildren();analysisPanel.hidden=false;
  analysisPanel.appendChild(textNode("h4","cal-analysis-title","Agent 建议 · 请检查后再确认"));
  if(result.summary){analysisPanel.appendChild(textNode("div","cal-analysis-note",result.summary));}
  analysisPanel.appendChild(textNode("div","cal-analysis-note","分析结果不会自动写入待办；可修改或取消每条建议。只有点击下方确认按钮后，选中的事项才会一次性保存。"));
  var cards=[];
  result.suggestions.forEach(function(item,index){
    var card=document.createElement("fieldset");card.className="cal-analysis-card";
    card.appendChild(textNode("legend","","建议 "+(index+1)));
    var choose=document.createElement("label");choose.className="cal-analysis-check";
    var checkbox=document.createElement("input");checkbox.type="checkbox";checkbox.checked=true;
    choose.appendChild(checkbox);choose.appendChild(document.createTextNode("添加这条建议"));card.appendChild(choose);
    var titleInput=addInput(card,"待办内容","text",item.title,300);
    var dateInput=addInput(card,"到期日期","date",item.due_date,0);
    var dueTimeInput=addInput(card,"到期时间（北京时间）","time",item.due_time,0);
    var reminderInput=addInput(card,"提醒时间（北京时间）","datetime-local",item.reminder_at,0);
    var row=document.createElement("div");row.className="cal-analysis-select-row";
    var priorityLabelEl=document.createElement("label");priorityLabelEl.appendChild(document.createTextNode("优先级"));
    var prioritySelect=document.createElement("select");
    [["low","低"],["normal","普通"],["high","高"]].forEach(function(opt){var option=document.createElement("option");option.value=opt[0];option.textContent=opt[1];prioritySelect.appendChild(option);});
    prioritySelect.value=item.priority||"normal";priorityLabelEl.appendChild(prioritySelect);row.appendChild(priorityLabelEl);card.appendChild(row);
    if(item.reason){card.appendChild(textNode("div","cal-analysis-reason","建议理由："+item.reason));}
    (item.conflicts||[]).forEach(function(conflict){
      var when=conflict.due_date+(conflict.due_time?" "+conflict.due_time:"");
      card.appendChild(textNode("div","cal-analysis-conflict","可能冲突："+conflict.title+"（"+when+"）"+(conflict.reason?" · "+conflict.reason:"")));
    });
    var conflictIds=(item.conflicts||[]).map(function(c){return c.id;});
    (item.same_day||[]).forEach(function(other){if(conflictIds.indexOf(other.id)>=0){return;}
      card.appendChild(textNode("div","cal-analysis-note","同日已有待办（无法判断时段冲突）："+other.title+(other.due_time?" · "+other.due_time:"")));
    });
    cards.push({card:card,checkbox:checkbox,title:titleInput,date:dateInput,time:dueTimeInput,reminder:reminderInput,priority:prioritySelect});
    analysisPanel.appendChild(card);
  });
  var confirm=document.createElement("button");confirm.type="button";confirm.className="cal-analysis-confirm";confirm.textContent="确认添加选中建议";
  confirm.addEventListener("click",function(){
    if(saving){return;}
    var items=[];
    for(var i=0;i<cards.length;i++){
      var c=cards[i];if(!c.checkbox.checked){continue;}
      var title=c.title.value.trim();
      if(!title){setStatus("请为选中的建议填写待办内容");c.title.focus();return;}
      if(c.time.value&&!c.date.value){setStatus("选中的建议有到期时间但没有日期，请先补日期");c.date.focus();return;}
      items.push({title:title,due_date:c.date.value,due_time:c.time.value,reminder_at:c.reminder.value,priority:c.priority.value});
    }
    if(!items.length){setStatus("请至少选择一条建议");return;}
    saving=true;confirm.disabled=true;confirm.textContent="保存中…";setStatus("");
    post("/api/todos/confirm-analysis",{items:items}).then(function(d){
      clearAnalysis();analysisPanel.hidden=false;analysisPanel.appendChild(textNode("div","cal-analysis-note","已确认并添加 "+d.todos.length+" 条待办。"));
      form.hidden=true;setStatus("");$("calTodoClose").focus();loadMonth(true);
    }).catch(function(err){setStatus(err.message||"保存失败，请重试");confirm.disabled=false;confirm.textContent="确认添加选中建议";})
      .then(function(){saving=false;});
  });
  analysisPanel.appendChild(confirm);
}
function pollAnalysis(seq){
  if(seq!==analysisSeq||!currentAnalysis){return;}
  if(Date.now()-analysisStarted>300000){
    analysisPanel.replaceChildren(textNode("div","cal-todo-error","等待超过 5 分钟仍未收到回复。可检查 Agent 是否在线后，再点击「重新分析」。"));
    if(analyzeBtn){analyzeBtn.disabled=false;analyzeBtn.textContent="重新分析";}return;
  }
  var url="/api/todos/analyze?id="+encodeURIComponent(currentAnalysis.analysis_id)+"&agent="+encodeURIComponent(currentAnalysis.agent);
  get(url).then(function(d){
    if(seq!==analysisSeq){return;}
    if(d.status==="ready"){renderAnalysis(d.analysis,seq);return;}
    if(d.status==="error"){throw new Error(d.msg||"Agent 返回的建议无法使用");}
    analysisTimer=setTimeout(function(){pollAnalysis(seq);},2500);
  }).catch(function(err){
    if(seq!==analysisSeq){return;}
    analysisPanel.replaceChildren(textNode("div","cal-todo-error",err.message||"读取分析结果失败"));
    if(analyzeBtn){analyzeBtn.disabled=false;analyzeBtn.textContent="重新分析";}
  });
}
function startAnalysis(){
  if(!analysisPanel||!analyzeBtn||saving||$("calTodoId").value){return;}
  var title=$("calTodoTitle").value.trim();if(!title){setStatus("请先填写待办内容，再点击 AI 分析");$("calTodoTitle").focus();return;}
  clearAnalysis();var seq=analysisSeq;analysisPanel.hidden=false;analysisPanel.appendChild(textNode("div","cal-analysis-note","正在发送给工作台 Agent；这一步只请求建议，不会保存或修改待办。"));
  analyzeBtn.disabled=true;analyzeBtn.textContent="分析中…";setStatus("");analysisStarted=Date.now();
  var body={title:title,due_date:$("calTodoDueDate").value,due_time:$("calTodoDueTime").value,
    reminder_at:$("calTodoReminder").value,priority:$("calTodoPriority").value};
  post("/api/todos/analyze",body).then(function(d){
    if(seq!==analysisSeq){return;}
    currentAnalysis={analysis_id:d.analysis_id,agent:d.agent};
    analysisPanel.replaceChildren(textNode("div","cal-analysis-note","分析请求已发送给 "+d.agent+"；等待 Agent 返回建议中……"));
    pollAnalysis(seq);
  }).catch(function(err){
    if(seq!==analysisSeq){return;}
    analysisPanel.replaceChildren(textNode("div","cal-todo-error",err.message||"分析请求发送失败"));
    analyzeBtn.disabled=false;analyzeBtn.textContent="AI 分析";
  });
}
$("calDayTodoAdd").addEventListener("click",function(){openForm(null);});
$("calDayTodoClose").addEventListener("click",closeDayDialog);
var calTable=$("calTable");if(calTable){calTable.addEventListener("click",function(ev){var cell=ev.target.closest&&ev.target.closest("td.cal-pick");if(cell){openDayDialog(cell);}});}
$("calTodoCancel").addEventListener("click",resetForm);
$("calTodoClose").addEventListener("click",resetForm);
if(dialog){dialog.addEventListener("cancel",function(ev){ev.preventDefault();resetForm();});}
if(analyzeBtn){analyzeBtn.addEventListener("click",startAnalysis);}
list.addEventListener("click",onListClick);
$("calTodoDueDate").addEventListener("change",function(){if(!this.value){$("calTodoDueTime").value="";}});
form.addEventListener("submit",function(ev){
  ev.preventDefault();if(saving){return;}
  var body={id:$("calTodoId").value,title:$("calTodoTitle").value.trim(),due_date:$("calTodoDueDate").value,
    due_time:$("calTodoDueTime").value,reminder_at:$("calTodoReminder").value,priority:$("calTodoPriority").value};
  if(!body.title){setStatus("请填写待办内容");return;}
  if(body.due_time&&!body.due_date){setStatus("设置到期时间前，请先选日期");return;}
  saving=true;$("calTodoSave").disabled=true;setStatus("保存中…");
  post("/api/todos/save",body).then(function(){resetForm();loadMonth(true);})
    .catch(function(err){setStatus(err.message||"没保存上，请重试");})
    .then(function(){saving=false;$("calTodoSave").disabled=false;$("calTodoSave").textContent=$("calTodoId").value?"保存修改":"保存待办";});
});
window.addEventListener("wb-calendar-change",function(ev){
  var next=(ev.detail&&ev.detail.date)||"";if(!/^\d{4}-\d{2}-\d{2}$/.test(next)){return;}
  var monthChanged=next.slice(0,7)!==selectedDate.slice(0,7);selectedDate=next;
  if(monthChanged){loadedMonth="";loadMonth(true);}else{render();}
});
/* 实时更新（2026-12-02）：别处（Agent、联动、撤销、另一台设备）改了待办 / 日历，安静重读本月；
   编辑框开着时绝不覆盖正在填的内容，同一条被改过只出提示条「载入最新」（WBC.onData 也会收到本页撤销发的 wb-data-change） */
function checkForm(changes){
  if(!formItem||form.hidden||!dialog||!dialog.open){return;}
  var mine=formItem,id=mine.id,hit=false;
  changes.forEach(function(c){if(c.type==="all"||c.id===id||!c.id){hit=true;}});
  if(!hit){return;}
  get("/api/todos").then(function(d){   // 不带月份 = 全部（含没日期的），改了日期的也找得到
    if(formItem!==mine){return;}
    var all=(d.todos||[]).concat(d.unplanned||[]),now=null;
    all.forEach(function(x){if(x.id===id){now=x;}});
    if(now&&fp(now)===fp(mine)){return;}
    var who=WBC.byText(changes);
    WBC.staleBar(form,now?{text:"这条待办刚"+(who?"被"+who:"在别的页面或设备上")+"改过。你正在改的还没保存，点「载入最新」会换成那边的内容。",
      action:"载入最新",onAction:function(){if(formItem===mine){openForm(now);setStatus("已载入最新内容");}}}
      :{text:"这条待办已经在别处删除了，保存不上；要留着就关掉后新建一条。",action:"关闭编辑",onAction:resetForm});
  }).catch(function(){});
}
if(window.WBC&&WBC.onData){WBC.onData(["todo","calendar"],function(changes){loadedMonth="";loadMonth(true,true);checkForm(changes);});}
else{window.addEventListener("wb-data-change",function(){loadedMonth="";loadMonth(true);});}   // 别处改了数据（撤销 Agent 操作等）：重读本月待办
loadMonth(true);
focusStart();
})();
