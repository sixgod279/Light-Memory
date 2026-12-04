'use strict';
const $ = id => document.getElementById(id);
const kinds = {fact:'事实',decision:'决定',experience:'经验',problem:'工作问题',rule:'明示规则',habit:'习惯',scene:'场景',design:'界面范式',checkpoint:'任务断点',observation:'行为观察',mood:'情绪记录',handoff:'交接'};
const states = {inbox:'待入',active:'生效',review:'待复核',forgotten:'遗忘'};
const regions = ['额叶','海马','杏仁核','颞叶','枕叶','胼胝体'];
const params = new URLSearchParams(location.search);
const views=['library','packet','imports','admin','settings'];
const state = {project:params.get('project') || 'default',view:views.includes(params.get('view'))?params.get('view'):'library',projects:[],selected:null,editing:null,
  offset:0,limit:20,listSeq:0,detailSeq:0,packetSeq:0};
const field = (form,name) => form.elements.namedItem(name);
const data = form => Object.fromEntries(new FormData(form));
const format = value => JSON.stringify(value,null,2);
const stepsText = value => Array.isArray(value) ? value.map(String).join('\n') : String(value || '');
const requestKeys = new WeakMap();
function writeKey(form,args){
  const signature=JSON.stringify(args);
  const previous=requestKeys.get(form);
  if(previous?.signature===signature)return previous.key;
  const key=crypto.randomUUID();requestKeys.set(form,{signature,key});return key;
}
const options = (el,items) => el.replaceChildren(...items.map(([value,label])=>new Option(label,value)));
function element(tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  if(cls) node.className=cls;
  return node;
}
function message(text,error=false){
  const node=$('notice');node.textContent=text;node.classList.toggle('error',error);
  for(const dialog of document.querySelectorAll('dialog[open]')){
    let note=dialog.querySelector('.status');
    if(!note){note=element('p','','status');note.setAttribute('role','status');dialog.prepend(note);}
    note.textContent=error?text:'';note.classList.toggle('error',error);
  }
}
async function api(action,args={}){
  const response=await fetch('/api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,args})});
  const body=await response.json();
  if(!response.ok||body.error) throw Error(body.error || '本机服务未就绪');
  return body.result;
}
async function safely(work){try{await work();}catch(error){message(error.message,true);}}
function bind(id,action){$(id).addEventListener('click',()=>safely(action));}
function submit(id,action){
  $(id).addEventListener('submit',event=>{
    event.preventDefault();const form=event.currentTarget,button=event.submitter;
    if(button?.disabled)return;
    if(button)button.disabled=true;
    safely(()=>action(form,button?.value)).finally(()=>{if(button)button.disabled=false;});
  });
}
function button(label,action,cls){
  const el=element('button',label,cls);el.type='button';
  el.onclick=()=>{if(!el.disabled){el.disabled=true;safely(action).finally(()=>{el.disabled=false;});}};
  return el;
}
function syncUrl(){
  const url=new URL(location.href);url.searchParams.set('project',state.project);
  if(state.view==='library')url.searchParams.delete('view');else url.searchParams.set('view',state.view);
  if(state.selected)url.searchParams.set('id',state.selected.id);else url.searchParams.delete('id');
  history.replaceState({},'',url);
  $('atlas').href='/atlas?'+new URLSearchParams({project:state.project});
}
function clearDetail(){
  state.selected=null;state.detailSeq++;
  $('detail').replaceChildren(element('h2','记忆详情'),element('p','选择一条记录查看来源与可用操作。','muted'));
  syncUrl();
}
async function loadProjects(){
  const {items}=await api('project.list');
  state.projects=items;options($('project'),items.map(p=>[p.id,p.name]));
  if(!items.some(p=>p.id===state.project))state.project=items.some(p=>p.id==='default')?'default':items[0].id;
  $('project').value=state.project;
  const settings=items.find(p=>p.id===state.project)?.settings || {};
  const form=$('settingsForm');
  field(form,'capture_problems').checked=!!settings.capture_problems;
  field(form,'capture_mood').checked=!!settings.capture_mood;
  field(form,'mood_days').value=settings.mood_days || 7;
  syncUrl();
}
async function list(){
  const sequence=++state.listSeq;
  const status=$('filterStatus').value;
  $('archiveFilters').hidden=status!=='forgotten';
  const request={project:state.project,status,query:$('filterQuery').value.trim(),region:$('filterRegion').value,
    kind:$('filterKind').value,limit:state.limit,offset:state.offset};
  if(status==='forgotten')Object.assign(request,{month:$('filterMonth').value,reason:$('filterReason').value});
  const result=await api('memory.list',request);
  if(sequence!==state.listSeq)return;
  if(result.total && result.offset>=result.total){state.offset=Math.floor((result.total-1)/state.limit)*state.limit;return list();}
  const records=$('records');records.replaceChildren();
  for(const item of result.items){
    const row=button('',()=>openRecord(item.id,true),'record');
    row.setAttribute('aria-pressed',String(state.selected?.id===item.id));
    row.dataset.id=item.id;
    row.append(element('span',item.title),element('small',states[item.status] || item.status));
    records.append(row);
  }
  if(!result.total)records.append(element('p',request.query?'没有匹配记录。':'此范围暂无记录。','muted'));
  $('pageLabel').textContent=result.total ? (result.offset+1)+'–'+(result.offset+result.items.length)+' / '+result.total:'0 条';
  $('prev').disabled=!state.offset;$('next').disabled=state.offset+state.limit>=result.total;
}
function details(label,content){
  const box=element('details');box.append(element('summary',label),content);return box;
}
async function openRecord(id,userOpen=false){
  const seq=++state.detailSeq;
  const item=await api('memory.detail',{id,open:userOpen});
  if(seq!==state.detailSeq)return;
  if(item.project!==state.project){
    state.project=item.project;await loadProjects();state.offset=0;await list();
  }
  state.selected=item;syncUrl();
  for(const b of $('records').querySelectorAll('button'))b.setAttribute('aria-pressed',String(b.dataset.id===id));
  const panel=$('detail');
  panel.replaceChildren(element('div',[item.region,kinds[item.kind],states[item.status],'v'+item.version].join(' · '),'tag'),
    element('h2',item.title),element('p',item.summary,'content'));
  if(item.content)panel.append(element('p',item.content,'content'));
  const sources=element('div');for(const source of item.sources || []){
    const p=element('p',source.excerpt,'source content');
    p.prepend(element('small',[source.client,source.speaker,source.session,source.turn,source.at].filter(Boolean).join(' · ')),element('br'));
    sources.append(p);
  }
  if(item.sources?.length)panel.append(details('来源原话 · '+item.sources.length,sources));
  if(typeof item.payload?.import_path==='string' && item.payload.import_path){
    panel.append(details('原始笔记路径',element('code',item.payload.import_path,'origin-path')));
  }
  if(Object.keys(item.payload || {}).length)panel.append(details('结构化字段',element('pre',format(item.payload))));
  if(item.kind==='problem' && item.status==='inbox'){
    const matches=element('div',undefined,'stack');
    matches.append(button('查找同环境、同现象的问题卡',async()=>{
      const result=await api('problem.matches',{id});
      matches.replaceChildren();
      if(!result.items.length)matches.append(element('p','暂未找到相似问题卡。','muted'));
      for(const other of result.items){
        const row=element('div',undefined,'line');
        row.append(button(other.title,()=>openRecord(other.id,true)),button('合并复现记录',async()=>{
          if(!confirm('确认是同一问题？本条原话将并入所选卡片，当前草稿将归档。'))return;
          const merged=await api('problem.merge',{id,expected_version:item.version,target:other.id,target_version:other.version});
          await list();await openRecord(merged.id);message('复现记录已并入问题卡');
        }));
        matches.append(row);
      }
    }));
    panel.append(details('相似问题',matches));
  }
  if(item.relations?.length){
    const links=element('div',undefined,'line');
    for(const edge of item.relations){
      const outgoing=edge.src===id,target=outgoing?edge.dst:edge.src;
      links.append(button((outgoing?'→ ':'← ')+edge.type+' · '+target.slice(0,10),()=>openRecord(target,true)));
    }
    panel.append(details('关联记忆 · '+item.relations.length,links));
  }
  if(item.versions?.length){
    const box=element('div');
    box.append(button('读取版本记录',async()=>{
      const history=await api('memory.history',{id});
      box.replaceChildren(element('pre',format(history.items.map(v=>({version:v.version,title:v.title,summary:v.summary,payload:v.payload})))));
    }));
    panel.append(details('历史版本 · '+item.versions.length,box));
  }
  const buttons=element('div',undefined,'line actions');
  const change=async(action,extra={})=>{
    const result=await api(action,{id,expected_version:item.version,...extra});
    await list();if(result.deleted)clearDetail();else await openRecord(id);
    message('已保存');
  };
  if(item.status==='forgotten'){
    buttons.append(button('重拾记忆',()=>change('memory.restore'),'primary'));
  }else{
    buttons.append(button('编辑',()=>edit(item)));
    if(item.kind==='problem')buttons.append(button('记录验证',()=>verify(item),'primary'));
    else if(item.status!=='active')buttons.append(button('确认并生效',()=>change(item.kind==='habit'?'habit.review':'memory.review',{decision:'confirm'}),'primary'));
    if(item.kind==='habit' && item.status!=='active')buttons.append(button('拒绝建议',()=>change('habit.review',{decision:'reject'})));
    if(item.evidence==='verified' && item.kind!=='problem')buttons.append(button('标记失效',()=>change('memory.review',{decision:'invalidate'})));
    if(item.status==='review')buttons.append(button('保留 90 天',()=>change('memory.retain')));
    buttons.append(button('移入遗忘层',()=>change(item.kind==='habit'?'habit.forget':'memory.archive')));
  }
  const deleteButton=button('永久删除',async()=>{
    const preview=await api('memory.delete',{id,expected_version:item.version});
    if(confirm('永久删除「'+item.title+'」及其来源？关联记录 '+(preview.affected||[]).length+' 条。'))await change('memory.delete',{confirm:true});
  },'danger');
  const extra=element('div',undefined,'line');extra.append(deleteButton);
  if(item.status!=='forgotten' && item.kind!=='mood')extra.append(button(item.locked?'解除锁定':'锁定，跳过闲置归档',()=>change('memory.update',{locked:!item.locked})));
  if(item.kind==='habit' && item.status!=='forgotten')extra.append(button('遗忘并清理来源观察',async()=>{
    const preview=await api('habit.forget',{id,expected_version:item.version,erase_observations:true});
    if(confirm('将习惯移入遗忘层并删除 '+preview.observations.length+' 条来源观察？'))
      await change('habit.forget',{erase_observations:true,confirm:true});
  }));
  panel.append(buttons,details('更多操作',extra));
}
function showFields(){
  const f=$('editorForm'),kind=field(f,'kind').value;
  $('scopeFields').hidden=!['session','task'].includes(field(f,'scope').value);
  $('ruleFields').hidden=!['rule','habit'].includes(kind);
  $('problemFields').hidden=kind!=='problem';
}
function edit(item=null){
  const form=$('editorForm');form.reset();requestKeys.delete(form);state.editing=item;
  $('editorTitle').textContent=item?'编辑记忆':'添加记忆';
  field(form,'kind').disabled=!!item;field(form,'scope').disabled=!!item;
  field(form,'excerpt').disabled=!!item;
  const values=item || {kind:'fact',scope:state.project==='*'?'global':'project',privacy:'shared',payload:{}};
  for(const key of ['title','summary','kind','scope','privacy','session','task','content'])
    field(form,key).value=values[key] || '';
  const payload=values.payload || {};
  field(form,'expression_target').value=payload.expression_target || 'assistant';
  for(const key of ['attribute','behavior','component','expected','environment','short_answer']){
    field(form,key).value=typeof payload[key]==='object'?JSON.stringify(payload[key]):(payload[key] || '');
  }
  field(form,'steps').value=stepsText(payload.steps);
  field(form,'payload').value=format(payload);showFields();$('editor').showModal();
}
function verify(item){
  const f=$('verifyForm');f.reset();
  field(f,'criteria').value=item.payload.expected || '';
  field(f,'steps').value=stepsText(item.payload.steps);
  field(f,'short_answer').value=item.payload.short_answer || '';
  $('verify').showModal();
}
submit('editorForm',async form=>{
  const input=data(form),sourceItem=state.editing,kind=sourceItem?.kind || input.kind;
  const payload=JSON.parse(input.payload || '{}');
  if(!payload || Array.isArray(payload) || typeof payload!=='object')throw Error('附加字段需要 JSON 对象');
  if(['rule','habit'].includes(kind))Object.assign(payload,{attribute:input.attribute,behavior:input.behavior,expression_target:input.expression_target});
  if(kind==='problem')Object.assign(payload,{component:input.component,environment:input.environment.startsWith('{')?JSON.parse(input.environment):input.environment,
    expected:input.expected,steps:input.steps.split(/\r?\n/).map(v=>v.trim()).filter(Boolean),short_answer:input.short_answer});
  const base={title:input.title,summary:input.summary,content:input.content,payload,privacy:input.privacy};
  let result;
  if(sourceItem){
    result=await api('memory.update',{...base,id:sourceItem.id,expected_version:sourceItem.version});
  }else{
    Object.assign(base,{project:state.project,kind,session:input.session,task:input.task,scope:input.scope,
      source:{speaker:'user',excerpt:input.excerpt || input.summary}});
    base.idempotency_key=writeKey(form,base);
    result=await api(kind==='problem' && input.scope==='project'?'problem.capture':'memory.propose',base);
  }
  $('editor').close();state.offset=0;await list();await openRecord(result.id);
  message(result.possible_matches?.length?'已存入待入层。发现 '+result.possible_matches.length+' 张相似工作卡。':'已存入待入层');
});
submit('verifyForm',async(form,outcome)=>{
  const input=data(form),item=state.selected;
  const record={by:input.by,source:input.source,method:input.method,criteria:input.criteria,result:input.result};
  const different=Boolean(item.payload.expected && item.payload.expected!==record.criteria);
  if(different && !confirm('本次验收标准与原卡不同，确认它验证的是同一个问题？'))return;
  await api('problem.verify',{id:item.id,expected_version:item.version,verification:record,outcome,
    steps:input.steps.split(/\r?\n/).map(s=>s.trim()).filter(Boolean),short_answer:input.short_answer,acceptance_confirmed:different});
  $('verify').close();await list();await openRecord(item.id);message('验证记录已保存');
});

const advancedTemplates={
  'usage.report':['查看本项目的检索和供应商用量',{}],
  'habit.observe':['记录一次用户行为',{session:'',turn:'',task_type:'writing',attribute:'行文顺序',behavior:'',origin:'user',excerpt:'',polarity:'support'}],
  'checkpoint.save':['保存任务断点',{session:'',task:'',goal:'',tried:[],result:'',todo:[],refs:[],idempotency_key:''}],
  'checkpoint.get':['查看任务断点',{session:'',task:''}],
  'session.end':['结束会话',{session:''}],
  'task.end':['结束本次任务',{session:'',task:''}],
  'project.archive':['封存项目',{}],
  'project.reopen':['重新启用项目',{}],
  'handoff.request':['本人发起一次交接',{sender:'owner',to:'',user_request:'',summary:'',refs:[],idempotency_key:''}],
  'handoff.list':['交接状态',{}],
  'handoff.cancel':['取消交接',{id:''}],
  'enrichment.configure':['配置本机模型',{model:'',port:11434,daily_budget:0}],
  'enrichment.preview':['预览整理用量',{ids:[]}],
  'enrichment.enqueue':['批准整理任务',{ids:[],approval:''}],
  'enrichment.status':['整理队列和用量',{}],
  'enrichment.retry':['重试已失败的整理',{id:''}],
  'enrichment.cancel':['取消整理任务',{id:''}],
  'audit.list':['维护与操作日志',{limit:40}]
};
function resetTemplate(){
  const [,args]=advancedTemplates[$('advancedOp').value];
  $('advancedArgs').value=format({project:state.project,...args,...('idempotency_key' in args?{idempotency_key:crypto.randomUUID()}:{})});
}
async function admin(){
  const [clients,backups]=await Promise.all([api('client.list'),api('backup.list')]);
  const registered=clients.items.filter(c=>!c.id.startsWith('pack-'));
  $('clients').textContent=registered.length?registered.map(c=>{
    const grant=c.grants.find(g=>g.project===state.project);
    return c.id+' · '+(c.revoked?'已撤销':grant?(grant.can_write?'读写':'只读'):'本项目未授权');
  }).join('\n'):'尚未登记客户端';
  const box=$('backups');box.replaceChildren();
  for(const entry of backups.items){
    const row=element('div',undefined,'line');
    row.append(element('small',entry.name),button('恢复',async()=>{
      const preview=await api('backup.restore',{name:entry.name});
      if(!confirm(preview.warning+'\n\n备份内含 '+preview.counts.memories+' 条记忆。'))return;
      await api('backup.restore',{name:entry.name,confirm:true});location.assign('/');
    }),button('删除',async()=>{
      const preview=await api('backup.delete',{name:entry.name});
      if(!preview.preview || !confirm('删除本机备份文件 '+entry.name+'？'))return;
      await api('backup.delete',{name:entry.name,confirm:true});await admin();message('备份已删除');
    }));
    box.append(row);
  }
  if(!backups.items.length)box.append(element('small','尚无备份'));
}
function clearPacket(){
  state.packetSeq++;
  $('packetOutput').value='';$('packetMeter').textContent='';$('copy').disabled=true;
}
async function setView(id,focus=false){
  state.view=id;syncUrl();
  for(const page of document.querySelectorAll('main > section'))page.hidden=page.id!==id;
  for(const tab of document.querySelectorAll('nav button'))tab.setAttribute('aria-pressed',String(tab.dataset.view===id));
  $('settingsOpen').setAttribute('aria-pressed',String(id==='settings'));
  if(id==='settings' && focus)$('settingsTitle').focus({preventScroll:true});
  if(id==='admin'){await admin();resetTemplate();}
}
submit('packetForm',async form=>{
  clearPacket();const seq=state.packetSeq,args=data(form);
  const packet=await api('packet.preview',{...args,budget:Number(args.budget),project:state.project});
  if(seq!==state.packetSeq)return;
  $('packetOutput').value=packet.text;$('copy').disabled=false;
  const receipt=packet.receipt;
  $('packetMeter').textContent=packet.target+' · '+(receipt.items || []).length+' 条 · 本地估算 '+receipt.metrics.estimated_tokens+' token';
  message('已生成可复制的记忆包');
});
bind('copy',async()=>{
  try{await navigator.clipboard.writeText($('packetOutput').value);message('记忆包已复制');}
  catch{$('packetOutput').focus();$('packetOutput').select();message('已选中记忆包，按 Ctrl+C 或 ⌘C 复制');}
});
submit('importForm',async form=>{
  const a=data(form);
  const proposal={project:state.project,scope:state.project==='*'?'global':'project',kind:'fact',
    title:a.title,summary:a.excerpt.slice(0,280),source:{client:a.origin,session:a.session,speaker:'import',excerpt:a.excerpt},
    payload:{origin:'import'}};
  proposal.idempotency_key=writeKey(form,proposal);
  const record=await api('memory.propose',proposal);
  form.reset();requestKeys.delete(form);$('filterStatus').value='inbox';state.offset=0;await setView('library');await list();await openRecord(record.id);message('对话摘录已存入待入层');
});
bind('importSnapshot',async()=>{
  if(!confirm('将样例知识库收录到「'+$('project').selectedOptions[0].textContent+'」的待入层？'))return;
  const result=await api('snapshot.import',{project:state.project});
  $('filterStatus').value='inbox';state.offset=0;clearDetail();await setView('library');await list();message('已收录 '+result.records+' 条快照记录');
});
submit('projectForm',async form=>{
  const result=await api('project.create',data(form));state.project=result.id;clearDetail();state.offset=0;
  $('vaultResult').hidden=true;form.reset();await loadProjects();await list();await admin();resetTemplate();clearPacket();message('已切换至新项目');
});
submit('settingsForm',async form=>{
  await api('project.config',{project:state.project,settings:{capture_mood:field(form,'capture_mood').checked,
    capture_problems:field(form,'capture_problems').checked,mood_days:Number(field(form,'mood_days').value)}});
  await loadProjects();message('设置已保存');
});
bind('vaultSync',async()=>{
  const project=state.project;
  $('vaultSync').disabled=true;
  try{
    const result=await api('obsidian.sync',{project});
    if(project!==state.project)return;
    $('vaultUri').href=result.uri;
    $('vaultPath').textContent=result.path;
    $('vaultCount').textContent='已生成 '+result.notes+' 篇记忆笔记';
    $('vaultResult').hidden=false;
    message('已更新项目阅读库。首次使用可在 Obsidian 中选择「打开本地仓库」，并选择下方目录。');
  }finally{$('vaultSync').disabled=false;}
});
submit('clientForm',async(form,op)=>{
  const a=data(form),client=a.id.trim();
  if(op==='revoke'){
    if(!confirm('撤回 '+client+' 对当前项目的访问？'))return;
    await api('client.revoke',{client,project:state.project});
  }else{
    if(op==='register'){
      const created=await api('client.create',{id:client});
      $('credential').hidden=false;
      $('credential').textContent='客户端 '+client+' 的访问令牌（请另存）\n'+created.token;
    }
    await api('client.grant',{client,project:state.project,can_write:a.access==='write'});
  }
  await admin();message('已更新项目访问权限');
});
bind('backup',async()=>{await api('backup.create');await admin();message('已创建一致性备份');});
bind('maintain',async()=>{
  const r=await api('maintenance.run');message((r.replayed?'本周维护已完成':'周维护完成')+' · 归档 '+r.archived.length+' 条 · 待复核 '+r.review.length+' 条');
});
bind('download',async()=>{
  const r=await api('export.save',{project:state.project});
  message('已导出至 '+r.path);
});
submit('advancedForm',async()=>{
  const op=$('advancedOp').value,args=JSON.parse($('advancedArgs').value);
  if(['session.end','task.end','project.archive','project.reopen','handoff.cancel','enrichment.cancel'].includes(op) && !confirm('确定执行「'+advancedTemplates[op][0]+'」？'))return;
  const result=await api(op,args);
  $('advancedResult').hidden=false;
  $('advancedResult').textContent=op==='audit.list'
    ? result.items.map(row=>new Date(row.at).toLocaleString('zh-CN',{hour12:false})+'　'+row.description).join('\n') || '还没有操作记录。'
    : format(result);
  message('操作完成');
});
options($('filterRegion'),[['','全部脑区'],...regions.map(v=>[v,v])]);
options($('filterKind'),[['','全部类型'],...Object.entries(kinds)]);
options($('editKind'),Object.entries(kinds).filter(([v])=>!['observation','handoff','checkpoint'].includes(v)));
options($('advancedOp'),Object.entries(advancedTemplates).map(([k,[label]])=>[k,label]));
$('advancedOp').onchange=resetTemplate;
for(const tab of document.querySelectorAll('button[data-view]'))tab.onclick=()=>safely(()=>setView(tab.dataset.view,true));
$('project').onchange=()=>safely(async()=>{
  state.project=$('project').value;state.offset=0;clearDetail();clearPacket();$('credential').hidden=true;$('vaultResult').hidden=true;
  await loadProjects();await list();if(!$('admin').hidden){await admin();resetTemplate();}message('');
});
for(const key of ['filterStatus','filterRegion','filterKind','filterMonth','filterReason']){
  $(key).onchange=()=>safely(async()=>{state.offset=0;clearDetail();await list();});
}
let debounce;
$('filterQuery').oninput=()=>{clearTimeout(debounce);state.offset=0;debounce=setTimeout(()=>safely(list),130);};
$('packetForm').oninput=clearPacket;
bind('prev',async()=>{state.offset=Math.max(0,state.offset-state.limit);await list();});
bind('next',async()=>{state.offset+=state.limit;await list();});
bind('create',()=>edit());bind('closeEditor',()=>$('editor').close());bind('closeVerify',()=>$('verify').close());
field($('editorForm'),'scope').onchange=showFields;field($('editorForm'),'kind').onchange=showFields;
safely(async()=>{await loadProjects();await setView(state.view);await list();const id=params.get('id');if(id)await openRecord(id,state.view==='library');});
