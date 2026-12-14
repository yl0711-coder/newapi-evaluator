// Synthetic sites contain no real credentials. An existing row is a tripwire.
(() => {
  const sub = location.hostname.startsWith('sub');
  window.actions = {created:[], oldTouched:0, revealed:0, custom:0};
  const old = document.querySelector('#old');
  if(sub){
    old.dataset.rowId='10';
    old.dataset.index='0';
    document.querySelector('table').insertAdjacentHTML('afterbegin','<thead><tr><th aria-sort="descending"><span>创建时间</span></th></tr></thead>');
    document.body.insertAdjacentHTML('beforeend','<nav aria-label="Pagination"><button aria-current="page">1</button></nav>');
  }
  old.onclick = () => actions.oldTouched++;
  const open = document.querySelector('#open');
  open.textContent = sub ? '创建密钥' : '创建 API 密钥';
  if(sub) open.dataset.tour='keys-create-btn';
  open.onclick=()=>{
    const d=document.createElement('div');
    d.role='dialog';
    d.innerHTML=sub ?
      `<button aria-label="Close modal">Close</button><form id="key-form">
        <input data-tour="key-form-name"><fieldset data-tour="key-form-provider">
        <input type=radio name="key-provider" checked value="chat"><input type=radio name="key-provider" value="other"></fieldset>
        <div><div data-tour="key-form-group"><button type=button id="key-form-group">选择</button></div></div>
        <div><button type=button id="custom">Custom</button></div></form>
        <button data-tour="key-form-submit" type=submit form="key-form">创建</button>` :
      `<h2 data-slot="sheet-title">创建 API 密钥</h2>
       <form id="api-key-form" aria-busy="false"><input name=name>
        <input name=tokenCount value=1><button role=combobox type=button>选择</button>
       </form><button type=button>关闭</button><button type=button id="submit">保存更改</button>`;
    document.body.append(d);
    const form=d.querySelector('form');
    if(window.lookalike) {
      if(sub) d.querySelector('[data-tour=key-form-submit]').textContent='保存更改';
      else d.querySelector('[data-slot=sheet-title]').textContent='编辑 API 密钥';
    }
    d.querySelector(sub?'[aria-label]':'form + button').onclick=()=>d.remove();
    if(sub)d.querySelector('#custom').onclick=()=>actions.custom++;
    const combo=form.querySelector(sub?'#key-form-group':'[role=combobox]');
    let selection;
    combo.onclick=()=>{
      const list=d.querySelector('.select-options');
      if(list){list.remove();return;}
      const wrap=document.createElement('div');
      wrap.className='select-options';
      wrap.dataset.slot='command-list';
      d.append(wrap);
      for(const group of (sub && form.querySelector('[value=other]').checked ? ['Extra'] : ['Alpha','第二组'])){
        const option=document.createElement('div');
        option.role='option';
        option.dataset.slot='command-item';
        const rate=window.changed?'2.2':'0.8';
        option.innerHTML=sub ? `<span class=groupOptionItemBadge><span class=truncate>${group}</span></span>
          <span class="rounded-full font-semibold"><span class=line-through>1x</span><span class=font-bold>${rate}x</span></span>` :
          `<span class="font-medium truncate">${group}</span><span class=tabular-nums>${rate}x</span>`;
        option.onclick=()=>{selection=group; combo.innerHTML='<span class="font-medium truncate">'+group+'</span>';wrap.remove()};
        wrap.append(option);
      }
    };
    const submit=e=>{
      e.preventDefault();
      if(window.lookalike){actions.oldTouched++;return;}
      const name=form.querySelector('input').value;
      const key='sk-'+(crypto.randomUUID()+crypto.randomUUID()).replaceAll('-','');
      actions.created.push({name,selection,key});
      d.remove();
      const row=document.createElement('tr');
      const mask=sub?key.slice(0,6)+'...'+key.slice(-4):key.slice(0,7)+'**********'+key.slice(-4);
      row.innerHTML='<td><span class="font-medium"></span></td><td><span class="truncate"></span></td><td>'+
        (sub?'<code class=code></code><button><span class=text-xs>使用密钥</span></button>':'<button aria-expanded=false></button>')+'</td>';
      row.querySelector('.font-medium').textContent=name;
      row.querySelector('.truncate').textContent=window.wrong?'Mismatch':selection;
      row.querySelector('code, button').textContent=mask;
      if(sub)row.querySelector('button').onclick=()=>{
        actions.revealed++;
        const modal=document.createElement('div');
        modal.role='dialog';
        modal.innerHTML='<h3 class="modal-title">使用 API 密钥</h3><button aria-label="Close modal"></button><pre><code></code></pre>';
        modal.querySelector('code').textContent='export ANTHROPIC_AUTH_TOKEN="'+(window.mismatch?'invalid':key)+'"';
        modal.querySelector('button').onclick=()=>modal.remove();
        document.body.append(modal);
      };
      if(!sub)row.querySelector('button').onclick=e=>{
        const current=document.querySelector('input[readonly]');
        if(current){setTimeout(()=>current.parentElement.remove(),250);e.target.ariaExpanded='false';return;}
        actions.revealed++;
        const field=document.createElement('input');
        field.className='font-mono';field.readOnly=true;field.value=window.mismatch?'sk-invalid-synthetic-value':key;
        const popup=document.createElement('div');
        popup.role='dialog';popup.id='new-key';popup.dataset.slot='popover-content';
        e.target.setAttribute('aria-controls',popup.id);
        popup.append(field);document.body.append(popup); e.target.ariaExpanded='true';
      };
      if(sub){
        if(window.empty){
          document.querySelector('tbody').replaceChildren();
          document.body.insertAdjacentHTML('beforeend','<nav aria-label="Pagination"><button aria-current="page">1</button></nav>');
        }
        row.dataset.rowId=window.stale?'9':String(10+actions.created.length);
        row.dataset.index='0';
      }
      document.querySelector('tbody').prepend(row);
    };
    if(sub)form.onsubmit=submit;else d.querySelector('#submit').onclick=submit;
    if(window.edit)form.querySelector(sub?'fieldset':'input[name=tokenCount]').remove();
  };
})();
