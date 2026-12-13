import {esc} from './ui.js';

export function knowledgeCitationView(citations=[]){
  if(!Array.isArray(citations)||!citations.length)return '';
  return `<section class="knowledge-citations"><h3 class="small-heading">知识库依据 · ${citations.length} 条</h3>${citations.map(item=>`<article class="evidence"><small>${esc(item.title||'知识文档')} · #${Number(item.document_id)||'—'}${item.source?' · '+esc(item.source):''} · 相关度 ${Math.round((Number(item.similarity)||0)*100)}%</small>${esc(item.excerpt||'')}</article>`).join('')}</section>`;
}
