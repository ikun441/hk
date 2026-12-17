import {api} from './api.js';
import {esc,labels,heading,panel,empty,field,input,textarea,select,formHandler,toast,modal,closeModal,canAdmin,isSuper,pager,bindPager,fullDate} from './ui.js';

export async function renderAdmin(root,tab='users',page=1,query=''){
  if(!canAdmin())throw new Error('当前账号没有系统管理权限');
  root.innerHTML=heading('系统管理','维护团队账号、客户权限与数据处理规则。','','ADMINISTRATION / 系统设置')+`<div class="tabs">${[['users','账号与权限'],['departments','部门管理'],['assignments','客户归属'],['knowledge','向量知识库'],['audits','操作日志'],['settings','AI与基础设置']].map(([k,l])=>`<button data-tab="${k}" class="${k===tab?'active':''}">${l}</button>`).join('')}</div><div id="admin-body"></div>`;
  root.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>renderAdmin(root,b.dataset.tab).catch(e=>toast(e.message)));const content=root.querySelector('#admin-body');
  if(tab==='users'){
    const data=await api(`/admin/users?page=${page}&page_size=15`);
    content.innerHTML=panel('团队账号',`<div class="table-wrap"><table><thead><tr><th>姓名 / 账号</th><th>角色</th><th>客户范围</th><th>部门 ID</th><th>状态</th><th>操作</th></tr></thead><tbody>${data.items.map(u=>`<tr><td class="name">${esc(u.display_name)}<span class="minor">${esc(u.username)} · #${u.id}</span></td><td>${labels[u.role]}</td><td>${labels[u.scope]}</td><td>${u.department_id||'—'}</td><td>${u.active?'启用':'已停用'}${u.must_change_password?' · 待改密':''}</td><td><button class="text" data-edit="${u.id}">编辑权限</button></td></tr>`).join('')}</tbody></table></div>${pager(data)}`,'<button class="primary" id="new-user">＋ 新建账号</button>');
    content.querySelector('#new-user').onclick=()=>userForm(null,()=>renderAdmin(root,'users',page)).catch(e=>toast(e.message));content.querySelectorAll('[data-edit]').forEach(b=>b.onclick=()=>userForm(data.items.find(u=>u.id===Number(b.dataset.edit)),()=>renderAdmin(root,'users',page)).catch(e=>toast(e.message)));bindPager(content,p=>renderAdmin(root,'users',p));
  }else if(tab==='departments'){
    const data=await api('/admin/departments');
    content.innerHTML=panel('部门管理',data.length?`<div class="table-wrap"><table><thead><tr><th>部门ID</th><th>部门名称</th><th>创建时间</th><th>操作</th></tr></thead><tbody>${data.map(d=>`<tr><td>#${d.id}</td><td>${esc(d.name)}</td><td>${fullDate(d.created_at)}</td><td>${isSuper()?`<button class="text" data-dept="${d.id}">编辑</button>`:'仅超级管理员可编辑'}</td></tr>`).join('')}</tbody></table></div>`:empty('暂无部门','新建部门后，可为员工和客户配置归属。'),isSuper()?'<button class="primary" id="new-dept">＋ 新建部门</button>':'');
    if(isSuper()){content.querySelector('#new-dept').onclick=()=>departmentForm(null,()=>renderAdmin(root,tab));content.querySelectorAll('[data-dept]').forEach(b=>b.onclick=()=>departmentForm(data.find(d=>d.id===Number(b.dataset.dept)),()=>renderAdmin(root,tab)));}
  }else if(tab==='assignments'){
    content.innerHTML=panel('客户归属与跨部门协作',`<div class="panel-body"><p class="admin-note">在客户档案的“编辑档案”中调整负责员工及所属部门。超级管理员可勾选额外授权员工，支持跨部门协作。管理员仅可分配本部门客户。所有变更均记录审计日志。</p><a href="#customers"><button class="primary">前往客户管理</button></a></div>`);
  }else if(tab==='knowledge'){
    await renderKnowledge(content,root,page,query);
  }else if(tab==='audits'){
    const data=await api(`/admin/audits?page=${page}&page_size=20`);content.innerHTML=panel('关键操作审计',`<div class="table-wrap"><table><thead><tr><th>操作时间</th><th>操作人</th><th>操作</th><th>对象</th><th>详情</th></tr></thead><tbody>${data.items.map(a=>`<tr><td>${fullDate(a.created_at)}</td><td>${a.user_id?'#'+a.user_id:'本地管理工具'}</td><td>${esc(a.action)}</td><td>${esc(a.entity||'—')}</td><td class="wrap">${esc(JSON.stringify(a.detail))}</td></tr>`).join('')}</tbody></table></div>${pager(data)}`);bindPager(content,p=>renderAdmin(root,tab,p));
  }else{
    const data=await api('/admin/settings');
    const ai=data.ai||{};
    content.innerHTML=panel('AI接口状态',`<div class="panel-body"><dl class="info-list"><dt>运行模式</dt><dd>真实 AI 服务</dd><dt>密钥状态</dt><dd>${ai.configured?'已配置（不会回显）':'未配置'}</dd><dt>模型</dt><dd>${esc(ai.model)}</dd><dt>接口地址</dt><dd>${esc(ai.base_url)}</dd><dt>会话时长</dt><dd>${data.session_hours} 小时</dd></dl><p class="hint">AI 配置保存后立即对新请求生效，不需要重启服务。API Key 只写入服务端权限受限的配置文件，浏览器不会获取原值。</p></div>`)+panel('系统基础设置与数据规则',`<form class="panel-body"><div class="form-grid">${field('企业工作空间名称',input('company_name',data.company_name,'text','required maxlength="100"'))}${field('AI模型',input('ai_model',ai.model,'text','required maxlength="200"'))}${field('AI接口地址',input('ai_base_url',ai.base_url,'url','required maxlength="500" placeholder="https://api.example.com/v1"'),true,'支持 HTTPS 远程服务；本机模型可使用 http://127.0.0.1:端口。')}${field('新的 API Key',input('ai_api_key','','password','maxlength="1000" autocomplete="new-password" placeholder="留空则保留当前密钥"'),true,ai.configured?'已配置密钥；不会回显。填写新值后立即替换。':'尚未配置密钥。')}${field('',`<label class="check"><input name="clear_ai_api_key" type="checkbox">清除当前 API Key</label>`,true)}</div><p><label class="check"><input name="external_ai_enabled" type="checkbox" ${ai.external_ai_enabled?'checked':''} ${isSuper()?'':'disabled'}>允许调用已配置的外部 AI</label></p>${field('外部数据处理规则',textarea('data_policy',data.ai.data_policy,'maxlength="4000" placeholder="说明合法处理依据、允许外发的范围、人工脱敏责任与服务商的数据保留约定"'),true)}<p class="hint">每次真实调用仍需员工确认授权和敏感内容检查。自动脱敏覆盖客户名称、联系人、已存联系方式及常见手机、邮箱、证件账号格式，不能保证识别所有敏感信息。</p><p class="error"></p>${isSuper()?'<div class="actions"><button type="submit" class="primary">保存并立即生效</button></div>':'<p class="hint">仅超级管理员可保存设置。</p>'}</form>`);
    if(isSuper())formHandler(content.querySelector('form'),async values=>{
      const payload={company_name:values.company_name,external_ai_enabled:values.external_ai_enabled==='on',data_policy:values.data_policy,ai_model:values.ai_model,ai_base_url:values.ai_base_url,ai_api_key:values.ai_api_key||null,clear_ai_api_key:values.clear_ai_api_key==='on'};
      await api('/admin/settings',{method:'PUT',body:payload});
      const workspaceName=document.querySelector('#workspace-name');if(workspaceName)workspaceName.textContent=values.company_name;
      toast('系统设置已保存，AI 配置已热更新');await renderAdmin(root,'settings');
    });else content.querySelectorAll('input,textarea,select').forEach(e=>e.disabled=true);
  }
}

async function renderKnowledge(content,root,page=1,query='',folderId=''){
  const [settings,departments,folderResponse]=await Promise.all([
    api('/admin/knowledge/settings'),api('/admin/departments'),api('/admin/knowledge/folders'),
  ]);
  const folders=Array.isArray(folderResponse)?folderResponse:(folderResponse.items||[]);
  const params=new URLSearchParams({page:String(page),page_size:'15',q:query});
  if(folderId)params.set('folder_id',folderId);
  const data=await api(`/admin/knowledge?${params}`);
  const external=settings.provider==='openai_compatible';
  const folderOptions=[['','全部文件夹'],...folders.map(f=>[f.id,`${f.name}${f.department_id?` · ${departments.find(d=>d.id===f.department_id)?.name||`部门 #${f.department_id}`}`:' · 全局'}`])];
  content.innerHTML=panel('知识库设置',knowledgeSettingsMarkup(settings),isSuper()?'<span class="hint">超级管理员可调整</span>':'')+
    `<div class="panel-body"><p class="admin-note">维护供 AI 回复检索的业务资料。向量由所选嵌入模型生成；外部模型会接收经明确确认后提交的文本和检索问题。</p><div class="toolbar"><form id="knowledge-filter" class="toolbar" role="search">${input('q',query,'search','maxlength="200" placeholder="按标题搜索知识库"')}${select('folder_id',folderOptions,folderId)}<button type="submit">搜索文档</button>${query||folderId?'<button type="button" id="clear-knowledge-filter">清除</button>':''}</form><button type="button" id="new-knowledge-folder">＋ 新建文件夹</button></div></div>`+
    panel('知识文档',data.items.length?`<div class="table-wrap"><table><thead><tr><th>标题 / 来源</th><th>文件夹</th><th>可见范围</th><th>分块</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>${data.items.map(doc=>`<tr><td class="name">${esc(doc.title)}<span class="minor">${esc(doc.source||'未注明来源')} · #${doc.id}</span></td><td>${esc(folders.find(f=>f.id===doc.folder_id)?.name||'未归类')}</td><td>${doc.department_id?esc(departments.find(d=>d.id===doc.department_id)?.name||`部门 #${doc.department_id}`):'全局'}</td><td>${Number.isFinite(Number(doc.chunk_count))?Number(doc.chunk_count):0}</td><td>${doc.active?'启用':'停用'}</td><td>${fullDate(doc.created_at)}</td><td><button class="text" data-knowledge-edit="${doc.id}">编辑</button><button class="text danger" data-knowledge-delete="${doc.id}">删除</button></td></tr>`).join('')}</tbody></table></div>`:empty(query?'没有匹配的知识文档':'知识库还没有文档','新增业务资料后，可在下方检索预览中检查召回内容。'),`<button class="primary" id="new-knowledge">＋ 新增知识文档</button>`)+pager(data)+
    panel('检索预览',`<div class="panel-body"><p class="hint">输入业务问题，查看当前账号可用的知识片段及相关度。</p><form id="knowledge-search" class="toolbar">${isSuper()?select('department_id',[['','全局资料'],...departments.map(d=>[d.id,d.name])]):''}${input('query','','search','required maxlength="1000" placeholder="例如：客户如何准备首次申报材料？"')}${external?'<label class="check"><input name="external_embedding_consent" type="checkbox" required>我确认将检索问题发送给外部嵌入服务</label>':''}<button type="submit" class="primary">检索</button></form><div id="knowledge-search-results" aria-live="polite"></div><p class="error" id="knowledge-search-error"></p></div>`)+
    panel('向量索引维护',`<div class="panel-body"><p class="hint">当前有 <strong>${Number(settings.outdated_documents)||0}</strong> 篇文档的向量索引需要重建。更换模型后需要重建索引，重建会重新处理现有知识文档。</p><button type="button" class="danger" id="knowledge-reindex">重建全部向量索引</button><p class="error" id="knowledge-settings-error"></p></div>`);
  bindKnowledgeSettings(content,settings,root);
  content.querySelector('#knowledge-filter').onsubmit=e=>{e.preventDefault();const formData=new FormData(e.currentTarget),q=formData.get('q').trim(),selectedFolder=formData.get('folder_id');renderKnowledge(content,root,1,q,selectedFolder).catch(err=>toast(err.message));};
  const clear=content.querySelector('#clear-knowledge-filter');if(clear)clear.onclick=()=>renderKnowledge(content,root,1,'','').catch(err=>toast(err.message));
  content.querySelector('#new-knowledge-folder').onclick=()=>folderForm(departments,folders,()=>renderKnowledge(content,root,page,query,folderId)).catch(err=>toast(err.message));
  content.querySelector('#new-knowledge').onclick=()=>knowledgeForm(null,departments,folders,settings,()=>renderKnowledge(content,root,page,query,folderId)).catch(err=>toast(err.message));
  content.querySelectorAll('[data-knowledge-edit]').forEach(button=>button.onclick=()=>knowledgeForm(Number(button.dataset.knowledgeEdit),departments,folders,settings,()=>renderKnowledge(content,root,page,query,folderId)).catch(err=>toast(err.message)));
  content.querySelectorAll('[data-knowledge-delete]').forEach(button=>button.onclick=()=>deleteKnowledge(Number(button.dataset.knowledgeDelete),data.items.find(doc=>doc.id===Number(button.dataset.knowledgeDelete)),()=>renderKnowledge(content,root,page,query,folderId)));
  bindPager(content,next=>renderKnowledge(content,root,next,query,folderId));
  content.querySelector('#knowledge-search').onsubmit=async e=>{
    e.preventDefault();const form=e.currentTarget,results=content.querySelector('#knowledge-search-results'),error=content.querySelector('#knowledge-search-error');
    error.textContent='';results.setAttribute('aria-busy','true');results.innerHTML='<p class="hint">正在检索…</p>';
    try{
      const formData=new FormData(form),departmentId=formData.get('department_id');
      const body={query:formData.get('query').trim(),limit:5};if(isSuper())body.department_id=departmentId?Number(departmentId):null;if(external)body.external_embedding_consent=formData.get('external_embedding_consent')==='on';
      const response=await api('/knowledge/search',{method:'POST',body});
      results.innerHTML=response.items.length?`<div class="table-wrap"><table><thead><tr><th>资料</th><th>命中片段</th><th>相关度</th></tr></thead><tbody>${response.items.map(item=>`<tr><td class="name">${esc(item.title)}<span class="minor">${esc(item.source||'')} · #${Number(item.document_id)}</span></td><td class="wrap">${esc(item.excerpt)}</td><td>${Number.isFinite(Number(item.similarity))?Number(item.similarity).toFixed(3):'—'}</td></tr>`).join('')}</tbody></table></div>`:empty('没有找到相关资料','试试换一种问法，或补充更具体的关键词。');
    }catch(err){results.innerHTML='';error.textContent=err.message;}
    finally{results.setAttribute('aria-busy','false');}
  };
  content.querySelector('#knowledge-reindex').onclick=()=>reindexKnowledge(settings,content.querySelector('#knowledge-settings-error'),()=>renderKnowledge(content,root,page,query,folderId));
}

function knowledgeSettingsMarkup(settings){
  const provider=settings.provider||'hash';
  const presetModels=[['text-embedding-3-small','OpenAI · text-embedding-3-small','https://api.openai.com/v1'],['text-embedding-3-large','OpenAI · text-embedding-3-large','https://api.openai.com/v1'],['BAAI/bge-m3','SiliconFlow · BAAI/bge-m3','https://api.siliconflow.cn/v1'],['custom','自定义模型','']];
  const model=settings.model||'text-embedding-3-small';
  const knownModel=presetModels.some(([id])=>id===model);
  return `<form id="knowledge-settings-form" class="panel-body"><div class="form-grid">${field('嵌入模型来源',select('provider',[['hash','本地哈希向量（无需下载）'],['local_multilingual','本地多语言语义模型'],['openai_compatible','外部 OpenAI 兼容服务']],provider),true,'外部模型只在明确确认后处理文本。')}${provider==='openai_compatible'?`${field('模型预设',select('model_preset',[...presetModels.map(([id,label])=>[id,label])],knownModel?model:'custom'))}${field('模型名称',input('model',knownModel?model:model,'text','required maxlength="80"'))}${field('Base URL',input('base_url',settings.base_url||'https://api.openai.com/v1','url','required maxlength="500" placeholder="https://api.openai.com/v1"'),true,'仅填写你信任的 HTTPS 服务地址；每次调用会将 API Key 和本次确认的文本发送到该地址。')}${field('API Key',input('api_key','','password','maxlength="1000" autocomplete="new-password" placeholder="留空保留当前密钥"'),true,settings.api_key_configured?'已配置密钥；不会回显。留空会保留现有密钥。':'尚未配置密钥。')}${field('',`<label class="check"><input name="clear_api_key" type="checkbox">清除当前 API Key</label>`,true)}`:''}${provider==='local_multilingual'?`<div class="field wide"><p class="hint">本地模型：${esc(settings.model||'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')} · ${settings.model_downloaded?'已下载':'尚未下载'}</p><button type="button" id="download-embedding-model">${settings.model_downloaded?'重新下载':'下载本地模型'}</button><p class="error" id="knowledge-download-error"></p></div>`:''}</div>${isSuper()?`<p class="error" id="knowledge-settings-save-error"></p><div class="actions"><button type="submit" class="primary">保存知识库设置</button></div>`:'<p class="hint">仅超级管理员可修改模型和服务凭据。</p>'}</form>`;
}

function bindKnowledgeSettings(content,settings,root){
  const form=content.querySelector('#knowledge-settings-form');
  if(isSuper())formHandler(form,async values=>{
    const modelPreset=values.model_preset;
    const presetUrl={'text-embedding-3-small':'https://api.openai.com/v1','text-embedding-3-large':'https://api.openai.com/v1','BAAI/bge-m3':'https://api.siliconflow.cn/v1'};
    if(modelPreset&&modelPreset!=='custom'){values.model=modelPreset;if(!values.base_url)values.base_url=presetUrl[modelPreset];}
    delete values.model_preset;values.clear_api_key=values.clear_api_key==='on';
    await api('/admin/knowledge/settings',{method:'PUT',body:values});toast('知识库嵌入模型设置已保存');await renderAdmin(root,'knowledge');
  });else form.querySelectorAll('input,select,button').forEach(el=>el.disabled=true);
  const download=content.querySelector('#download-embedding-model');
  if(download)download.onclick=async()=>{download.disabled=true;const error=content.querySelector('#knowledge-download-error');error.textContent='';try{const result=await api('/admin/knowledge/settings/download',{method:'POST'});toast(result.message||'本地嵌入模型下载完成');await renderAdmin(root,'knowledge');}catch(e){error.textContent=e.message;download.disabled=false;}};
  const provider=form.querySelector('[name=provider]');
  provider.onchange=()=>{
    const nextProvider=provider.value;
    const nextSettings={...settings,provider:nextProvider,model:nextProvider==='local_multilingual'?'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2':nextProvider==='openai_compatible'?'text-embedding-3-small':settings.model};
    form.outerHTML=knowledgeSettingsMarkup(nextSettings);
    bindKnowledgeSettings(content,nextSettings,root);
  };
  const preset=form.querySelector('[name=model_preset]');
  if(preset)preset.onchange=()=>{const modelInput=form.querySelector('[name=model]'),base=form.querySelector('[name=base_url]'),id=preset.value;if(id==='custom'){modelInput.value='';modelInput.focus();}else{modelInput.value=id;base.value={'text-embedding-3-small':'https://api.openai.com/v1','text-embedding-3-large':'https://api.openai.com/v1','BAAI/bge-m3':'https://api.siliconflow.cn/v1'}[id];}};
}

function reindexKnowledge(settings,error,onDone){
  const external=settings.provider==='openai_compatible';
  const body=external?`<p class="hint">这会把现有知识文档发送到 ${esc(settings.model||'外部嵌入服务')} 并重新生成全部向量。</p><label class="check"><input id="reindex-external-consent" type="checkbox">我确认允许处理现有知识文档</label>`:'<p class="hint">这会使用当前本地模型重新生成全部知识向量。</p>';
  const dialog=modal('确认重建知识库索引',`${body}<p class="error" id="reindex-error"></p><div class="actions"><button id="confirm-reindex" class="danger">开始重建</button></div>`);
  dialog.querySelector('#confirm-reindex').onclick=async e=>{const button=e.currentTarget,consent=dialog.querySelector('#reindex-external-consent');if(external&&!consent.checked){consent.focus();return;}button.disabled=true;try{const result=await api('/admin/knowledge/settings/reindex',{method:'POST',body:{external_consent:external?consent.checked:false}});closeModal();toast(result.message||'知识库向量索引已重建');await onDone();}catch(err){dialog.querySelector('#reindex-error').textContent=err.message;button.disabled=false;}};
}

function folderForm(departments,folders,onSaved){
  const folderDepartment=isSuper()?select('department_id',[['','全局知识库'],...departments.map(d=>[d.id,d.name])]):input('department_id',departments[0]?.id??'','hidden');
  const body=`<form>${field('文件夹名称',input('name','','text','required maxlength="100"'))}${field('资料范围',folderDepartment,true,isSuper()?'全局文件夹可用于通用资料。':'文件夹仅供本部门资料使用。')}${folders.length?`<p class="hint">已有 ${folders.length} 个文件夹，可在列表筛选并将新文档归入文件夹。</p>`:''}<p class="error"></p><div class="actions"><button type="submit" class="primary">创建文件夹</button></div></form>`;
  const m=modal('新建知识库文件夹',body);
  formHandler(m.querySelector('form'),async values=>{values.department_id=values.department_id?Number(values.department_id):null;await api('/admin/knowledge/folders',{method:'POST',body:values});closeModal();toast('文件夹已创建');await onSaved();});
}

async function knowledgeForm(documentId,departments,folders,settings,onSaved){
  let doc=null;
  if(documentId)doc=await api(`/admin/knowledge/${documentId}`);
  const departmentOptions=isSuper()?[['','全局知识库'],...departments.map(d=>[d.id,d.name])]:departments.map(d=>[d.id,d.name]);
  const selectedDepartment=doc?.department_id??(isSuper()?'':departments[0]?.id??'');
  const departmentField=isSuper()?field('资料范围',select('department_id',departmentOptions,selectedDepartment),true,'全局资料可被所有授权员工检索；部门资料仅在相应部门范围内使用。'):
    `${field('资料范围',`<p>${esc(departments[0]?.name||'本部门')} · 仅本部门员工可检索</p>${input('department_id',departments[0]?.id??'','hidden')}`,true)}`;
  const initialFolderOptions=folders.filter(f=>String(f.department_id||'')===String(selectedDepartment||''));
  const folderField=`${field('文件夹',select('folder_id',[['','未归类'],...initialFolderOptions.map(f=>[f.id,f.name])],doc?.folder_id||''),true,'文件夹必须与资料所属范围一致。')}`;
  const external=settings.provider==='openai_compatible';
  const externalConsent=external?`<label class="check"><input name="external_embedding_consent" type="checkbox" required>我确认允许将本次${doc?'更新后的':'新增的'}知识文档内容发送给 ${esc(settings.model||'外部嵌入服务')} 生成向量</label>`:'';
  const m=modal(doc?'编辑知识文档':'新增知识文档',`<form>${field('文档标题',input('title',doc?.title||'','text','required maxlength="200"'))}${field('来源说明',input('source',doc?.source||'','text','maxlength="200" placeholder="例如：客户服务手册 v2"'))}${departmentField}${folderField}${field('知识内容',textarea('content',doc?.content||'','required maxlength="200000" rows="14" placeholder="粘贴已确认、适合供员工检索的业务资料…"'),true,'支持纯文本内容。保存后系统会切分内容并生成向量索引。') }<p class="hint">请只录入经过确认且适合当前可见范围的资料；避免粘贴不必要的客户个人信息。</p>${externalConsent}<p class="error"></p><div class="actions"><button type="submit" class="primary">保存文档</button></div></form>`,true);
  const docForm=m.querySelector('form');
  const departmentSelect=docForm.querySelector('[name=department_id]');
  if(departmentSelect?.tagName==='SELECT')departmentSelect.onchange=()=>{const selected=departmentSelect.value||null,folderSelect=docForm.querySelector('[name=folder_id]'),current=folderSelect.value;const available=folders.filter(f=>String(f.department_id||'')===String(selected||''));folderSelect.innerHTML=[['','未归类'],...available.map(f=>[f.id,f.name])].map(([v,l])=>`<option value="${esc(v)}" ${String(v)===String(current)?'selected':''}>${esc(l)}</option>`).join('');};
  formHandler(docForm,async values=>{
    values.department_id=values.department_id?Number(values.department_id):null;
    values.folder_id=values.folder_id?Number(values.folder_id):null;
    values.external_embedding_consent=values.external_embedding_consent==='on';
    await api(doc?`/admin/knowledge/${documentId}`:'/admin/knowledge',{method:doc?'PUT':'POST',body:values});
    closeModal();toast(doc?'知识文档已更新':'知识文档已加入知识库');await onSaved();
  });
}

function deleteKnowledge(id,doc,onSaved){
  const confirm=modal('删除知识文档',`<p class="hint">将从检索范围中移除“${esc(doc?.title||`文档 #${id}`)}”。</p><p class="error" id="knowledge-delete-error"></p><div class="actions"><button id="confirm-knowledge-delete" class="danger">确认删除</button></div>`);
  confirm.querySelector('#confirm-knowledge-delete').onclick=async e=>{const button=e.currentTarget;button.disabled=true;try{await api(`/admin/knowledge/${id}`,{method:'DELETE'});closeModal();toast('知识文档已删除');await onSaved();}catch(err){confirm.querySelector('#knowledge-delete-error').textContent=err.message;button.disabled=false;}};
}

async function userForm(user,onSaved){
  const departments=await api('/admin/departments');const u=user||{};
  const m=modal(user?'编辑账号与权限':'新建员工账号',`<form><div class="form-grid">${user?field('账号',`<p>${esc(u.username)} · #${u.id}</p>`):field('登录账号',input('username','','text','required minlength="2" maxlength="80" pattern="[a-zA-Z0-9_.@\\-]+"'))}${field('员工姓名',input('display_name',u.display_name,'text','required maxlength="100"'))}${!user?field('初始临时密码',input('password','','password','required minlength="12" maxlength="256" autocomplete="new-password"'),true,'首次登录必须修改；密码不得少于12位。'):''}${field('角色',select('role',(isSuper()?['superadmin','admin','employee','readonly']:['employee','readonly']).map(k=>[k,labels[k]]),u.role||'employee'))}${field('客户访问范围',select('scope',(isSuper()?['all','department','own','assigned']:['department','own','assigned']).map(k=>[k,labels[k]]),u.scope||'own'))}${field('所属部门',select('department_id',[['','未分配'],...departments.map(d=>[d.id,d.name])],u.department_id),true)}${user?field('账号状态',select('active',[['true','启用'],['false','停用']],String(u.active)),true):''}</div><p class="hint">管理员必须配置本部门范围，超级管理员必须配置全部范围。权限变更会撤销该账号现有会话。密码重置使用服务器管理工具。</p><p class="error"></p><div class="actions">${user?'<button type="button" class="danger" id="delete-user">删除账号</button>':''}<button type="submit" class="primary">保存账号</button></div></form>`);
  formHandler(m.querySelector('form'),async data=>{data.department_id=data.department_id?Number(data.department_id):null;if(user)data.active=data.active==='true';await api(user?`/admin/users/${u.id}`:'/admin/users',{method:user?'PUT':'POST',body:data});closeModal();toast('账号已保存');await onSaved();});
  if(user)m.querySelector('#delete-user').onclick=()=>{const confirm=modal('删除账号',`<p class="hint">删除 ${esc(u.display_name)} 将停用登录并保留其历史操作和客户归属。需要时请先调整客户负责人。</p><div class="actions"><button id="confirm" class="danger">确认删除</button></div>`);confirm.querySelector('#confirm').onclick=async()=>{try{await api(`/admin/users/${u.id}`,{method:'DELETE'});closeModal();toast('账号已删除');await onSaved();}catch(e){toast(e.message);}};};
}
function departmentForm(department,onSaved){const m=modal(department?'编辑部门':'新建部门',`<form>${field('部门名称',input('name',department?.name,'text','required maxlength="100"'))}<p class="error"></p><div class="actions">${department?'<button type="button" id="delete-dept" class="danger">删除空部门</button>':''}<button type="submit" class="primary">保存部门</button></div></form>`);formHandler(m.querySelector('form'),async data=>{await api(department?`/admin/departments/${department.id}`:'/admin/departments',{method:department?'PUT':'POST',body:data});closeModal();toast('部门已保存');await onSaved();});if(department)m.querySelector('#delete-dept').onclick=async()=>{try{await api(`/admin/departments/${department.id}`,{method:'DELETE'});closeModal();toast('部门已删除');await onSaved();}catch(e){toast(e.message);}};}
