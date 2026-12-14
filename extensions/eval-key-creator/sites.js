// Runs in the upstream tab's isolated world. No network, clipboard, cookies or login storage.
// The only submit controls accepted below must belong to a freshly opened create-only form.
async function upstream(op, expected, target) {
  const fail = message => { throw new Error(message); };
  const require = (ok, message = '页面与受支持的新建表单不符，已停止。') => {
    if (!ok) fail(message);
  };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (probe, message, ms=6000) => {
    const end = Date.now()+ms;
    do {
      const result = probe();
      if (result) return result;
      await sleep(70);
    } while (Date.now()<end);
    fail(message);
  };
  const all = (root, selector) => [...root.querySelectorAll(selector)];
  const only = nodes => { require(nodes.length===1); return nodes[0]; };
  const one = (root,selector) => only(all(root,selector));
  const text = node => node?.textContent.trim();
  const exact = (root, selector, value) => all(root,selector).filter(n => text(n)===value);
  const buttons = (root,re) => all(root,'button').filter(n => re.test(text(n)) && !n.disabled);
  const fill = (node,value) => {
    require(node instanceof HTMLInputElement && !node.disabled && !node.readOnly);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(node,value);
    node.dispatchEvent(new Event('input',{bubbles:true}));
    node.dispatchEvent(new Event('change',{bubbles:true}));
    require(node.value===value);
  };
  const createLabel=/^(Create API Key|创建\s*API\s*密钥)$/i;
  const newButton = () => buttons(document, createLabel).filter(b=>!b.closest('tr,form'));
  const subButton = () => all(document,'button[data-tour="keys-create-btn"]');
  const present = () => document.querySelector('[role=dialog],#key-form,#api-key-form');
  let submitted=false, created=false;
  try {
    require(location.protocol==='https:' && location.origin===expected && window===top);
    require(!present(),'请关闭上游已有弹窗或编辑表单，再重新操作。');
    const sub = subButton().length===1;
    require(sub || newButton().length===1, '请打开 New API 或 Sub2API 的个人密钥列表。');
    const kind=sub?'Sub2API':'New API';
    if (op==='identify') return {kind};
    require(kind===target.kind && ['scan','create'].includes(op));
    const table=only(all(document,'table').filter(t=>t.tBodies.length && t.getClientRects().length));
    const desktop=()=>require(matchMedia('(min-width: 768px)').matches && table.isConnected &&
      table.getClientRects().length && table.tBodies.length,'请使用桌面版密钥表格，窗口宽度至少 768 像素。');
    const firstPage=()=>{
      desktop();
      const query=new URLSearchParams(location.search);
      const message='请回到第一页，清除筛选，按创建时间倒序并滚到列表顶部。';
      if(!sub) {
        require(query.getAll('page').every(v=>v==='1') &&
          !['filter','token','status'].some(k=>query.get(k)), message);
        return [];
      }
      const rows=all(table,'tbody tr[data-row-id]');
      const pages=all(document,'nav[aria-label="Pagination"] button[aria-current=page]');
      const sorted=all(table,'th[aria-sort=descending] span').some(n=>/^(创建时间|Created)$/i.test(text(n)));
      const empty=all(table,'tbody tr').length===1 && !table.querySelector('tbody tr[data-index],tbody .animate-pulse') &&
        all(table,'tbody td').length===1 && all(table,'tbody td[colspan] .empty-state button')
          .some(button=>/^(创建密钥|Create API Key)$/i.test(text(button)));
      require(sorted && (rows.length ? rows[0].dataset.index==='0' && pages.length===1 && text(pages[0])==='1'
        : !pages.length && empty),message);
      const ids=rows.map(r=>Number(r.dataset.rowId));
      require(ids.every(id=>Number.isSafeInteger(id) && id>0),message);
      return ids;
    };
    firstPage();
    const findRow = name => all(document,'table tbody tr').filter(tr =>
      exact(tr,'td span.font-medium',name).length===1);
    if (op==='create' && findRow(target.name).length) return {duplicate:true};
    const open=only(sub?subButton():newButton());
    require(!open.closest('tr,form') && !open.disabled);
    open.click();
    const form=await until(()=>document.querySelector(sub?'form#key-form':'form#api-key-form[aria-busy=false]:not([inert])'),
      '新建表单未就绪，请检查登录状态与站点版本。');
    const dialog=form.closest('[role=dialog]');
    const assertCreate=()=>{
      require(form.isConnected && dialog && only(all(document,'[role=dialog]'))===dialog);
      if (sub) {
        one(form,'fieldset[data-tour="key-form-provider"]');
        one(form,'input[data-tour="key-form-name"]');
        const action=one(dialog,'button[type=submit][form=key-form][data-tour="key-form-submit"]');
        require(action.form===form && !action.disabled &&
          /^(创建|新建|Create)(?:\s*(?:API\s*)?(?:密钥|Key))?$/i.test(text(action)),
          '无法确认是新建密钥表单，已停止。');
      } else {
        require(createLabel.test(text(one(dialog,'[data-slot=sheet-title]'))));
        require(one(form,'input[name=tokenCount]').value==='1' && !form.inert);
      }
    };
    assertCreate();
    const input=one(form,sub?'input[data-tour="key-form-name"]':'input[name=name]');
    require(input.value==='','新建表单已有内容，未接管。');
    const providers=()=>all(form,'input[name=key-provider]:not(:disabled)');
    const trigger=()=>one(form,sub?'button#key-form-group':'button[role=combobox]');
    const options=()=>all(document,sub?'.select-options [role=option]:not([aria-disabled=true])':
      '[data-slot=command-list] [data-slot=command-item]:not([data-auto-group-effect])');
    const pickProvider=async provider=>{
      assertCreate();
      if (!sub) return;
      const radio=only(providers().filter(r=>r.value===provider));
      if (!radio.checked) { radio.click(); await sleep(150); }
      require(radio.checked);
    };
    const read=async provider=>{
      await pickProvider(provider);
      const button=trigger();
      require(button.getAttribute('aria-expanded')!=='true');
      button.click();
      await until(()=>options().length,'未找到可用分组。');
      await sleep(160);
      return options().map(node=>{
        const group=text(node.querySelector(sub?'.groupOptionItemBadge .truncate':'.font-medium.truncate'));
        const badges=all(node,sub?'span.rounded-full.font-semibold':'span.tabular-nums');
        if (badges.length!==1) return null;
        const badge=badges[0];
        const ratio=Number(text(badge?.querySelector('.font-bold')||badge)?.match(/^(\d+(?:\.\d+)?)x(?:\s|$)/i)?.[1]);
        if (!group || group==='auto' || !(ratio>0 && ratio<=1000) || group.length>80) return null;
        return {group,ratio,provider,node};
      }).filter(Boolean);
    };
    if (op==='scan') {
      const groups=[];
      for (const provider of sub?providers().map(r=>r.value):['']) {
        const entries=await read(provider);
        for (const {group,ratio} of entries) {
          if (entries.filter(g=>g.group===group).length===1) groups.push({group,ratio,provider});
        }
        trigger().click();
        await until(()=>!options().length,'请先关闭上游分组菜单。');
      }
      assertCreate();
      const close=sub?one(dialog,'button[aria-label="Close modal"]'):
        only(buttons(dialog,/^(关闭|Close)$/i).filter(b=>!b.closest('form') && !b.querySelector('svg')));
      close.click();
      await until(()=>!present(),'请先关闭空白新建窗口。');
      require(groups.length,'没有可确认名称和倍率的分组。');
      return {groups};
    }
    const matches=(await read(target.provider)).filter(g=>g.group===target.group);
    const chosen=only(matches);
    require(chosen.ratio===target.ratio,'倍率已变化，请重新读取。');
    chosen.node.click();
    await until(()=>!options().length && exact(trigger(),'span',target.group).length>0,'无法确认已选择的分组。');
    fill(input,target.name);
    // Keep the upstream's native generator selected. Never fill a custom secret.
    let key;
    const displayedMasks=new Set(all(table,sub?'td code.code':'td button').map(text));
    await sleep(120);
    const submit=sub?one(dialog,'button[type=submit][form=key-form][data-tour="key-form-submit"]'):
      only(buttons(dialog,/^(Save changes|保存更改)$/i).filter(b=>b.type==='button' && !b.closest('form')));
    assertCreate();
    require(input.value===target.name && !submit.disabled && !findRow(target.name).length);
    require(exact(trigger(),sub?'span.truncate':'span.font-medium.truncate',target.group).length===1);
    if (sub) require(!form.querySelector('input[type=text].font-mono') && submit.form===form && providers().some(r=>r.value===target.provider && r.checked));
    const previousIds=firstPage();
    submitted=true;
    submit.click();
    const row=await until(()=>{
      if (form.isConnected || present()) return false;
      const matches=findRow(target.name);
      return matches.length && only(matches);
    },'未确认新建结果。请检查列表，勿重复提交。',12000);
    created=true;
    firstPage();
    require(row===table.querySelector(sub?'tbody tr[data-row-id]':'tbody tr') &&
      (!sub || Number(row.dataset.rowId)>Math.max(0,...previousIds)),
      '无法确认列表首行是本次新增的记录，未读取密钥。');
    require(exact(row,'td span.truncate',target.group).length===1,'新记录的分组无法确认，未同步。');
    if (sub) {
      const mask=text(one(row,'code.code'));
      require(!displayedMasks.has(mask) && /^[A-Za-z0-9_-]{6}\.\.\.[a-f0-9]{4}$/.test(mask),
        '无法确认新密钥的掩码，未读取。');
      const use=only(buttons(row,/^(使用密钥|Use Key)$/i).filter(b=>b.querySelector('span.text-xs')));
      require(!present() && use.closest('tr')===row && !use.closest('form'));
      use.click();
      const modal=await until(()=>document.querySelector('[role=dialog]'),'未找到使用密钥窗口。');
      require(only(all(document,'[role=dialog]'))===modal &&
        /^(使用\s*API\s*密钥|Use API Key)$/i.test(text(one(modal,'h3.modal-title'))));
      try {
        require(row.isConnected && only(findRow(target.name))===row && text(one(row,'code.code'))===mask);
        // Native Sub2API secrets have a site prefix and 32 random bytes in hex.
        const candidates=new Set();
        for (const code of all(modal,'pre > code')) {
          for (const value of text(code).match(/[A-Za-z0-9_-]+/g)||[]) {
            if(/[a-f0-9]{64}$/.test(value) && value.startsWith(mask.slice(0,6)) && value.endsWith(mask.slice(-4))) candidates.add(value);
          }
        }
        require(candidates.size===1,'新密钥与掩码无法唯一匹配，未同步。');
        key=[...candidates][0];
      } finally {
        one(modal,'button[aria-label="Close modal"]').click();
      }
      await until(()=>!modal.isConnected,'请关闭使用密钥窗口并核查记录。');
    } else {
      const reveal=only(all(row,'button').filter(b=>/^sk-.{4}\*{10}.{4}$/.test(text(b))));
      const mask=text(reveal);
      require(!displayedMasks.has(mask),'此掩码已在列表出现，未读取。');
      require(!document.querySelector('[data-slot=popover-content]') && reveal.getAttribute('aria-expanded')==='false');
      let popup;
      reveal.click();
      try {
        key=await until(()=>{
          popup=document.getElementById(reveal.getAttribute('aria-controls'));
          if (!popup || reveal.getAttribute('aria-expanded')!=='true') return false;
          require(popup.matches('[data-slot=popover-content]') && reveal.closest('tr')===row);
          const fields=all(popup,'input[readonly].font-mono');
          if (!fields.length) return false;
          const value=only(fields).value;
          if (!/^sk-[A-Za-z0-9_-]{16,}$/.test(value)) return false;
          require(row.isConnected && only(findRow(target.name))===row && value.startsWith(mask.slice(0,7)) &&
            value.endsWith(mask.slice(-4)),'新 Key 掩码不一致，未同步。');
          return value;
        },'未取得本次新建的 Key，未同步。');
      } finally {
        if (reveal.isConnected && reveal.closest('tr')===row && reveal.getAttribute('aria-expanded')==='true') reveal.click();
      }
      await until(()=>!popup.isConnected,'请关闭新 Key 浮层并核查记录，未同步。');
    }
    return {key};
  } catch (error) {
    return {error:error.constructor===Error?error.message:'页面结构不匹配，已停止。', submitted,created};
  }
}
