import {api} from './api.js';
import {esc,heading,icon} from './ui.js';

const EXAMPLES=['概览我有权限查看的客户','哪些客户超过 7 天没有跟进？','知识库有哪些可参考的资料？'];
const SOURCE_LABELS={customer:'客户',message:'聊天',profile:'画像',knowledge:'知识库',statistics:'统计',summary:'汇总'};

function sourceView(sources=[]){
  if(!Array.isArray(sources)||!sources.length)return '';
  return `<details class="chat-sources"><summary>查看数据来源 · ${sources.length} 条</summary><div>${sources.map(source=>{
    const customerId=Number(source.customer_id);
    const label=esc(source.label||SOURCE_LABELS[source.type]||'数据来源');
    const title=Number.isSafeInteger(customerId)&&customerId>0?`<a href="#customer/${customerId}">${label}</a>`:`<strong>${label}</strong>`;
    return `<article><small>${esc(SOURCE_LABELS[source.type]||'数据')}</small>${title}${source.excerpt?`<p>${esc(source.excerpt)}</p>`:''}</article>`;
  }).join('')}</div></details>`;
}

export async function renderAiChat(root){
  const controller=new AbortController();
  const cfg=await api('/ai/chat/context',{signal:controller.signal});
  let disposed=false,busy=false,turns=[],customers=[],selectedCustomer=null,searchId=0,searchTimer;
  const isReal=cfg.mode==='real';
  const unavailable=isReal&&(!cfg.configured||!cfg.external_ai_enabled||!cfg.data_policy?.trim());
  root._dispose=()=>{disposed=true;controller.abort();clearTimeout(searchTimer);};
  root.innerHTML=heading('AI 对话','用自然语言查询当前账号有权限查看的数据。','','READ-ONLY ASSISTANT')+`
    <div class="chat-workspace">
      <aside class="panel chat-context" aria-label="对话查询范围">
        <div class="panel-head"><h2>查询范围</h2><span class="chat-readonly">只读</span></div>
        <div class="panel-body">
          <div class="chat-scope">${icon('users')}<div><strong>${esc(cfg.scope_label||'当前账号授权范围')}</strong><p>每次查询均按照当前账号权限过滤。</p></div></div>
          <label class="chat-field-label" for="chat-customer-search">聚焦客户</label>
          <input id="chat-customer-search" type="search" maxlength="200" placeholder="搜索可见客户" autocomplete="off" aria-describedby="chat-customer-hint">
          <label class="sr-only" for="chat-customer">选择查询客户</label>
          <select id="chat-customer"><option value="">全部授权客户</option></select>
          <p id="chat-customer-hint" class="hint" role="status">正在加载可选客户…</p>
          <div class="chat-capabilities"><h3>可查询内容</h3><ul>${(Array.isArray(cfg.capabilities)&&cfg.capabilities.length?cfg.capabilities:['客户资料与跟进情况','聊天记录与已确认画像','权限范围内的知识库']).map(item=>`<li>${esc(item)}</li>`).join('')}</ul></div>
          <p class="chat-boundary">AI 仅提供查询结果和解答，不能修改、删除或导入业务数据。</p>
        </div>
      </aside>
      <section class="panel chat-main" aria-label="AI 对话">
        <div class="panel-head"><div><h2>工作空间助手</h2><p id="chat-focus">正在查询全部授权客户</p></div><div class="toolbar"><span class="pill ${isReal?'ai':'mock'}">${isReal?'真实 AI':'Mock 演示'}</span><button id="chat-clear" type="button" class="text">新建对话</button></div></div>
        <div id="chat-messages" class="chat-messages" role="log" aria-label="对话消息" aria-live="polite" aria-relevant="additions text"></div>
        <form id="chat-form" class="chat-composer">
          ${unavailable?'<p class="error">真实 AI 尚未完成配置。请联系管理员配置密钥、外发规则和数据处理说明后使用。</p>':''}
          ${isReal?`<div class="chat-consent"><label class="check"><input id="chat-consent" type="checkbox" ${unavailable?'disabled':''}><span>我确认本次查询数据已获授权，可发送至已配置的外部 AI 服务。</span></label>${cfg.data_policy?`<details><summary>查看数据处理说明</summary><p>${esc(cfg.data_policy)}</p></details>`:''}</div>`:'<p class="hint chat-mode-note">Mock 模式使用本地数据生成演示结果，不调用外部 AI。</p>'}
          <label class="sr-only" for="chat-message">输入查询问题</label>
          <textarea id="chat-message" name="message" maxlength="2000" required rows="3" placeholder="例如：总结近期需要跟进的客户，并列出依据" ${unavailable?'disabled':''}></textarea>
          <p id="chat-error" class="error" role="alert"></p>
          <div class="chat-compose-actions"><span class="hint"><span id="chat-length">0</span>/2000 · Ctrl / ⌘ + Enter 发送</span><button type="submit" class="primary" id="chat-send" disabled>${icon('spark')}<span>发送</span></button></div>
        </form>
      </section>
    </div>`;

  const messages=root.querySelector('#chat-messages'),form=root.querySelector('#chat-form'),input=root.querySelector('#chat-message');
  const submit=root.querySelector('#chat-send'),error=root.querySelector('#chat-error'),clear=root.querySelector('#chat-clear');
  const focus=root.querySelector('#chat-focus'),search=root.querySelector('#chat-customer-search'),customerSelect=root.querySelector('#chat-customer');
  const consent=root.querySelector('#chat-consent'),hint=root.querySelector('#chat-customer-hint');

  function updateSubmit(){
    root.querySelector('#chat-length').textContent=input.value.length;
    submit.disabled=busy||unavailable||!input.value.trim()||(isReal&&!consent?.checked);
  }
  function welcome(){
    messages.innerHTML=`<div class="chat-welcome"><div class="chat-welcome-icon">${icon('spark')}</div><h2>今天想了解哪些数据？</h2><p>可以查询客户近况、整理沟通记录，或查找知识库依据。</p><div class="chat-examples">${EXAMPLES.map(text=>`<button type="button" data-example="${esc(text)}" ${unavailable?'disabled':''}>${esc(text)}<span aria-hidden="true">↗</span></button>`).join('')}</div></div>`;
    messages.querySelectorAll('[data-example]').forEach(button=>button.onclick=()=>{input.value=button.dataset.example;updateSubmit();input.focus();});
  }
  function appendMessage(role,content,data={}){
    if(messages.querySelector('.chat-welcome'))messages.replaceChildren();
    const article=document.createElement('article');article.className=`chat-message chat-message-${role}`;
    article.innerHTML=`<div class="chat-message-label">${role==='user'?'你':'工作空间助手'}${role==='assistant'?'<span class="chat-readonly">只读查询</span>':''}</div><div class="chat-message-body">${esc(content)}</div>${role==='assistant'?`${data.truncated?'<p class="chat-result-note">本次仅展示部分结果，可选择具体客户或缩小问题范围继续查询。</p>':''}${sourceView(data.sources)}`:''}`;
    messages.append(article);messages.scrollTop=messages.scrollHeight;
    return article;
  }
  function reset(){
    turns=[];input.value='';error.textContent='';consent&&(consent.checked=false);welcome();updateSubmit();
    focus.textContent=selectedCustomer?`正在查询：${selectedCustomer.name} · #${selectedCustomer.id}`:'正在查询全部授权客户';
  }
  async function loadCustomers(query=''){
    const id=++searchId;
    try{
      const result=await api(`/customers?page_size=30&q=${encodeURIComponent(query)}`,{signal:controller.signal});
      if(disposed||id!==searchId)return;
      customers=result.items||[];
      const options=selectedCustomer&&!customers.some(item=>item.id===selectedCustomer.id)?[selectedCustomer,...customers]:customers;
      customerSelect.innerHTML='<option value="">全部授权客户</option>'+options.map(item=>`<option value="${Number(item.id)}" ${item.id===selectedCustomer?.id?'selected':''}>${esc(item.name)} · #${Number(item.id)}</option>`).join('');
      hint.textContent=result.total>30?`找到 ${result.total} 个可见客户，显示前 30 个；继续输入名称缩小范围。`:`找到 ${result.total} 个可见客户。切换查询范围会开始新对话。`;
    }catch(err){if(!disposed&&id===searchId&&err.name!=='AbortError')hint.textContent=`客户列表加载失败：${err.message}`;}
  }
  search.addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadCustomers(search.value.trim()),250);});
  customerSelect.addEventListener('change',()=>{selectedCustomer=customers.find(item=>item.id===Number(customerSelect.value))||(selectedCustomer?.id===Number(customerSelect.value)?selectedCustomer:null);reset();});
  input.addEventListener('input',updateSubmit);
  consent?.addEventListener('change',updateSubmit);
  input.addEventListener('keydown',event=>{if((event.ctrlKey||event.metaKey)&&event.key==='Enter'&&!event.isComposing){event.preventDefault();if(!submit.disabled)form.requestSubmit();}});
  clear.onclick=()=>{reset();input.focus();};
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    if(submit.disabled||busy)return;
    const message=input.value.trim();
    busy=true;error.textContent='';updateSubmit();
    clear.disabled=true;customerSelect.disabled=true;search.disabled=true;input.disabled=true;if(consent)consent.disabled=true;
    const userMessage=appendMessage('user',message);
    const pending=document.createElement('p');pending.className='chat-pending';pending.setAttribute('role','status');pending.textContent='正在查询授权范围内的数据…';messages.append(pending);messages.scrollTop=messages.scrollHeight;
    submit.classList.add('is-loading');form.setAttribute('aria-busy','true');
    try{
      const result=await api('/ai/chat',{method:'POST',signal:controller.signal,body:{message,customer_id:selectedCustomer?.id||null,external_consent:!!consent?.checked,history:turns.slice(-8)}});
      if(disposed)return;
      pending.remove();appendMessage('assistant',result.answer,result);
      turns.push({role:'user',content:message},{role:'assistant',content:String(result.answer||'').slice(0,4000)});turns=turns.slice(-8);
      input.value='';
    }catch(err){
      if(disposed)return;
      pending.remove();userMessage.remove();error.textContent=err.message||'查询失败，请重试。';if(!messages.children.length)welcome();
    }finally{
      if(!disposed){busy=false;clear.disabled=false;customerSelect.disabled=false;search.disabled=false;input.disabled=unavailable;if(consent)consent.disabled=unavailable;submit.classList.remove('is-loading');form.setAttribute('aria-busy','false');updateSubmit();input.focus();}
    }
  });
  welcome();loadCustomers();
}
