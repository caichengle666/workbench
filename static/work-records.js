(function(){
  'use strict';
  var $=function(id){return document.getElementById(id);};
  var editor=$('wrEditor'),form=$('wrForm'),list=$('wrList'),more=$('wrMoreBtn');
  if(!editor||!form||!list||!more)return;
  var summary=$('wrSummary'),formStatus=$('wrFormStatus'),saveBtn=$('wrSaveBtn');
  var loaded=[],offset=0,total=0,generation=0,loading=false,timer=0,today='';
  /* 「今天」以这台设备的系统时间为准（2026-12-06）：浏览器本地日期，服务器给的 today 只在取不到时兜底 */
  function localToday(){return (window.WBC&&WBC.ymd)?WBC.ymd():(today||new Date().toLocaleDateString('sv-SE'));}
  function el(tag,cls,text){var n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
  function api(url){return WBC.api('GET',url,null,{cache:'no-store',strict:true,fail:'请求失败'});}   // 公共库 static/wb-common.js
  function post(url,body){return WBC.post(url,body,{cache:'no-store',strict:true,fail:'请求失败'});}
  function queryFor(at){var p=new URLSearchParams();var vals={from:$('wrFrom').value,to:$('wrTo').value,customer:$('wrCustomerFilter').value,category:$('wrCategoryFilter').value,due:$('wrDueFilter').value,q:$('wrQuery').value.trim(),limit:'100',offset:String(at)};Object.keys(vals).forEach(function(k){if(vals[k])p.set(k,vals[k]);});return p.toString();}
  function setOptions(select,values,selected){var keep=selected||select.value;select.textContent='';var all=el('option');all.value='';all.textContent='全部';select.appendChild(all);(values||[]).forEach(function(v){var o=el('option');o.value=v;o.textContent=v;select.appendChild(o);});if(keep&&Array.prototype.some.call(select.options,function(o){return o.value===keep;}))select.value=keep;}
  function field(card,label,value){if(!value)return;var box=el('div','wr-field');box.appendChild(el('b','',label));box.appendChild(el('p','',value));card.appendChild(box);}
  function reminderLabel(value){if(!value)return '';var today=localToday();if(value<today)return ['逾期提醒：'+value,'overdue'];if(value===today)return ['今天提醒','today'];return ['提醒日期：'+value,''];}
  function recordNode(r){
    var card=el('article','wr-record');card.setAttribute('data-id',r.id);
    var head=el('div','wr-record-head');head.appendChild(el('time','wr-record-date',r.work_date));head.appendChild(el('span','wr-category',r.category||'其他'));
    var reminder=reminderLabel(r.reminder_date);if(reminder.length){head.appendChild(el('span','wr-reminder'+(reminder[1]?' '+reminder[1]:''),reminder[0]));}
    card.appendChild(head);card.appendChild(el('h3','wr-customer',r.customer_project||'未注明客户 / 项目'));
    field(card,'工作内容',r.content);field(card,'工作结果',r.result);field(card,'下一步',r.next_step);
    var actions=el('div','wr-record-actions');var edit=el('button','wr-edit','编辑');edit.type='button';edit.setAttribute('data-action','edit');edit.setAttribute('data-id',r.id);
    var del=el('button','wr-delete','删除');del.type='button';del.setAttribute('data-action','delete');del.setAttribute('data-id',r.id);actions.appendChild(edit);actions.appendChild(del);card.appendChild(actions);return card;
  }
  function appendRecords(records,reset){if(reset){list.textContent='';loaded=[];}if(!records.length&&!loaded.length){list.appendChild(el('div','empty','没有符合条件的工作记录'));return;}var frag=document.createDocumentFragment();records.forEach(function(r){loaded.push(r);frag.appendChild(recordNode(r));});list.appendChild(frag);}
  function load(reset){
    if(reset){generation++;offset=0;list.textContent='';list.appendChild(el('div','empty','正在读取…'));}
    else if(loading)return;
    var current=reset?generation:generation,at=reset?0:offset;loading=true;more.disabled=true;more.textContent='读取中…';
    api('/api/work-records?'+queryFor(at)).then(function(d){if(current!==generation)return;today=d.today||today;total=d.total||0;appendRecords(d.records||[],reset);offset=at+(d.records||[]).length;more.hidden=offset>=total;more.textContent='加载更多';more.disabled=false;setTimeout(tryHl,0);
      summary.textContent='当前 '+total+' 条记录 · 已逾期提醒 '+(d.overdueCount||0)+' 条 · 未来 7 天提醒 '+(d.soonCount||0)+' 条';
      setOptions($('wrCustomerFilter'),d.customers||[],$('wrCustomerFilter').value);setOptions($('wrCategoryFilter'),d.categories||[],$('wrCategoryFilter').value);
    }).catch(function(err){if(current!==generation)return;list.textContent='';list.appendChild(el('div','empty',err.message||'工作记录读取失败，请重试'));more.hidden=true;summary.textContent='读取失败';}).then(function(){if(current===generation){loading=false;more.disabled=false;}});
  }
  // 全局搜索跳转（2026-11-30）：?hl=<记录 id> 读到那一条就滚过去并高亮；不在已读的页里就接着「加载更多」（最多 20 页）
  var hlId=(function(){try{var v=new URLSearchParams(location.search).get('hl')||'';return /^[0-9a-f]{32}$/.test(v)?v:'';}catch(e){return '';}})(),hlTries=0;
  function tryHl(){if(!hlId)return;var card=list.querySelector('.wr-record[data-id="'+hlId+'"]');
    if(card){hlId='';card.classList.add('wr-hit');try{card.scrollIntoView({block:'center'});}catch(e){}setTimeout(function(){card.classList.remove('wr-hit');},3000);return;}
    if(offset<total&&hlTries++<20){load(false);}else{hlId='';summary.textContent+=' · 要找的那条已不在了';}}
  function scheduleLoad(){clearTimeout(timer);timer=setTimeout(function(){load(true);},250);}
  function resetForm(){form.reset();$('wrId').value='';$('wrDate').value=localToday();$('wrCategory').value='客户跟进';$('wrFormSummary').textContent='＋ 新增一条工作记录';saveBtn.textContent='保存记录';formStatus.textContent='';}
  function openNew(){resetForm();editor.open=true;editor.scrollIntoView({behavior:'smooth',block:'start'});$('wrCustomer').focus({preventScroll:true});}
  function openEdit(id){var r=loaded.filter(function(x){return x.id===id;})[0];if(!r)return;$('wrId').value=r.id;$('wrDate').value=r.work_date;$('wrCustomer').value=r.customer_project;$('wrCategory').value=r.category;$('wrReminder').value=r.reminder_date;$('wrContent').value=r.content;$('wrResult').value=r.result;$('wrNext').value=r.next_step;$('wrFormSummary').textContent='编辑工作记录';saveBtn.textContent='保存修改';formStatus.textContent='';editor.open=true;editor.scrollIntoView({behavior:'smooth',block:'start'});$('wrContent').focus({preventScroll:true});}
  $('wrAddBtn').addEventListener('click',openNew);
  $('wrCancelBtn').addEventListener('click',function(){editor.open=false;resetForm();});
  form.addEventListener('submit',function(e){e.preventDefault();formStatus.textContent='';saveBtn.disabled=true;saveBtn.textContent='保存中…';var body={id:$('wrId').value,work_date:$('wrDate').value,customer_project:$('wrCustomer').value.trim(),category:$('wrCategory').value.trim(),reminder_date:$('wrReminder').value,content:$('wrContent').value.trim(),result:$('wrResult').value.trim(),next_step:$('wrNext').value.trim()};post('/api/work-records/save',body).then(function(){editor.open=false;resetForm();load(true);}).catch(function(err){formStatus.textContent=err.message||'保存失败，请重试';}).then(function(){saveBtn.disabled=false;saveBtn.textContent=$('wrId').value?'保存修改':'保存记录';});});
  $('wrResetBtn').addEventListener('click',function(){$('wrFrom').value='';$('wrTo').value='';$('wrCustomerFilter').value='';$('wrCategoryFilter').value='';$('wrDueFilter').value='';$('wrQuery').value='';load(true);});
  ['wrFrom','wrTo','wrCustomerFilter','wrCategoryFilter','wrDueFilter'].forEach(function(id){$(id).addEventListener('change',function(){load(true);});});
  $('wrQuery').addEventListener('input',scheduleLoad);$('wrQuery').addEventListener('keydown',function(e){if(e.key==='Enter'){e.preventDefault();clearTimeout(timer);load(true);}});
  more.addEventListener('click',function(){load(false);});
  if(!$('wrId').value){$('wrDate').value=localToday();}
  list.addEventListener('click',function(e){var b=e.target.closest('button[data-action]');if(!b)return;var id=b.getAttribute('data-id');if(b.getAttribute('data-action')==='edit'){openEdit(id);return;}var r=loaded.filter(function(x){return x.id===id;})[0];if(!r||!window.confirm('删除这条工作记录？此操作无法撤销。'))return;post('/api/work-records/delete',{id:id}).then(function(){load(true);}).catch(function(err){window.alert(err.message||'删除失败，请重试');});});
  load(true);
})();
