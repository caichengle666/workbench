/* 首页日历「日程汇总」（2026-11-28）：读 /api/calendar/events，在月历格子里画来源色点，
   点日期时在当天弹窗顶部列出日程（点一下打开同源链接）。待办仍由 calendar-todos.js 负责（红色数字徽标），这里不重复画。ES5。 */
(function(){
'use strict';
var tb=document.getElementById("calTable"),legend=document.getElementById("calHubLegend"),box=document.getElementById("calHubList");
if(!tb){return;}
var month="",events=[],sources=[],seq=0,selected="";
var pad=WBC.two;   // 公共库 static/wb-common.js
function sameOrigin(u){
  if(typeof u!=="string"||u.charAt(0)!=="/"||u.charAt(1)==="/"||u.indexOf("\\")>=0){return false;}
  try{var a=document.createElement("a");a.href=u;return a.protocol===location.protocol&&a.host===location.host;}catch(e){return false;}
}
function shown(){return events.filter(function(ev){return ev.source!=="todos";});}
function srcName(id){for(var i=0;i<sources.length;i++){if(sources[i].id===id){return sources[i].name;}}return id;}
function dots(){
  Array.prototype.forEach.call(tb.querySelectorAll(".cal-hub-dots"),function(n){n.parentNode.removeChild(n);});
  var by={};shown().forEach(function(ev){(by[ev.date]=by[ev.date]||[]).push(ev);});
  Object.keys(by).forEach(function(day){
    if(day.slice(0,7)!==month){return;}
    var td=tb.querySelector('td.cal-pick[data-d="'+String(parseInt(day.slice(-2),10))+'"]');if(!td){return;}
    var wrap=document.createElement("span");wrap.className="cal-hub-dots";
    var seen={},n=0,titles=[];
    by[day].forEach(function(ev){titles.push(srcName(ev.source)+"："+ev.title);if(seen[ev.source]||n>=3){return;}seen[ev.source]=1;n++;
      var d=document.createElement("i");d.style.background=ev.color||"#64748b";wrap.appendChild(d);});
    wrap.title=titles.join("\n");wrap.setAttribute("aria-label",by[day].length+" 项日程");td.appendChild(wrap);
  });
  if(legend){
    legend.textContent="";var used={};shown().forEach(function(ev){if(ev.date.slice(0,7)===month){used[ev.source]=ev.color||"#64748b";}});
    sources.forEach(function(s){if(!used[s.id]){return;}var it=document.createElement("span");var d=document.createElement("i");d.style.background=used[s.id];it.appendChild(d);it.appendChild(document.createTextNode(s.name));legend.appendChild(it);});
    legend.hidden=!legend.firstChild;
  }
}
function list(){
  if(!box){return;}
  box.textContent="";
  var day=shown().filter(function(ev){return ev.date===selected;});
  box.hidden=!day.length;if(!day.length){return;}
  var h=document.createElement("div");h.className="cal-hub-h";h.textContent="日程";box.appendChild(h);
  day.forEach(function(ev){
    var ok=ev.url&&sameOrigin(ev.url);
    var row=document.createElement(ok?"a":"div");row.className="cal-hub-item";row.setAttribute("data-src",ev.source);
    if(ok){row.href=ev.url;}
    var d=document.createElement("i");d.style.background=ev.color||"#64748b";row.appendChild(d);
    var body=document.createElement("span");body.className="cal-hub-body";
    var t=document.createElement("b");t.textContent=(ev.time?ev.time+" ":"")+ev.title;body.appendChild(t);
    var m=document.createElement("small");m.textContent=srcName(ev.source)+(ev.desc?" · "+ev.desc:"");body.appendChild(m);
    row.appendChild(body);
    if(ok){var go=document.createElement("em");go.textContent="打开 ›";row.appendChild(go);}
    box.appendChild(row);
  });
}
function load(y,m){
  var key=y+"-"+pad(m);if(key===month&&events){dots();list();return;}
  month=key;var s=++seq,last=new Date(y,m,0).getDate();
  fetch("/api/calendar/events?from="+key+"-01&to="+key+"-"+pad(last),{credentials:"same-origin"}).then(function(r){return r.json();}).then(function(d){
    if(s!==seq||!d||!d.ok){return;}events=d.events||[];sources=d.sources||[];dots();list();
  }).catch(function(){});
}
window.addEventListener("wb-calendar-change",function(ev){
  var x=ev.detail||{};selected=x.date||"";
  if(x.year&&x.month){var key=x.year+"-"+pad(x.month);if(key!==month){load(x.year,x.month);return;}}
  dots();list();
});
var start=(window.WBCalendar&&window.WBCalendar.getSelectedDate)?window.WBCalendar.getSelectedDate():"";
if(start){selected=start;load(parseInt(start.slice(0,4),10),parseInt(start.slice(5,7),10));}
function reloadMonth(){var k=month;month="";if(k){load(parseInt(k.slice(0,4),10),parseInt(k.slice(5,7),10));}}
/* 别处改了数据（实时更新 2026-12-02：Agent、联动、撤销、另一台设备；WBC.onData 也收本页撤销发的 wb-data-change）：重读本月日程。
   日程来源：待办、工作记录提醒（随手记的工作记录分类）、插件的日程来源 */
if(window.WBC&&WBC.onData){WBC.onData(["todo","calendar","record","note","plugin","plugin:*"],reloadMonth);}
else{window.addEventListener("wb-data-change",reloadMonth);}
window.WBCalendarHub={reload:reloadMonth};
})();
