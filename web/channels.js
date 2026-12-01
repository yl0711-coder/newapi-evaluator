const $ = id => document.getElementById(id);
let channels = [], protocolAvailable = false;
async function refresh() {
  const [data, platform] = await Promise.all([Workbench.api('/api/registry/channels'), Workbench.ready, ModelCoverage.load()]);
  protocolAvailable = platform.features.some(feature => feature.id === 'admission');
  channels = data.channels; ModelCoverage.setProtocolAvailable(protocolAvailable); $('protocol-entry').hidden = !protocolAvailable; ModelCoverage.setChannels(channels); render();
}
function render() {
  const query = $('search').value.trim().toLowerCase(), state = $('status-filter').value;
  const visible = channels.filter(c => ModelCoverage.matchesChannel(c.id) && (!state || c.status === state) && `${c.name} ${c.base_url} ${c.scope}`.toLowerCase().includes(query));
  $('count').textContent = `共 ${channels.length} 条连接记录，当前显示 ${visible.length} 条${channels.length > visible.length ? ' · 其余被状态、搜索或模型覆盖筛选隐藏；清除筛选可查看新录入渠道' : ''}`;
  $('list').replaceChildren(...visible.map(c => {
    const card = Workbench.node('article', '', 'panel record');
    card.append(Workbench.node('h3', c.name), Workbench.node('span', c.enabled ? (c.status === 'online' ? '已上线' : '已记录') : '已停用', 'badge'),
      Workbench.node('p', `${c.scope || '通用'} · ${c.multiplier}x · #${c.id}`), Workbench.node('p', c.base_url, 'muted'), Workbench.node('p', `凭据 ${c.credential_status || (c.has_key ? 'available' : 'missing')}`, 'hint'));
    if (c.note) card.append(Workbench.node('p', c.note, 'hint'));
    const actions = Workbench.node('div', '', 'actions'); const edit = Workbench.node('button', '编辑', 'secondary'); edit.addEventListener('click', () => open(c)); actions.append(edit); if(protocolAvailable){const protocol=Workbench.node('a','模型与协议检测');protocol.href='/admission/protocol/?channel='+c.id;actions.append(protocol);} card.append(actions, ModelCoverage.render(c)); return card;
  }));
  if (!visible.length) $('list').append(Workbench.node('p', '没有匹配的渠道。', 'muted'));
}
async function open(c = null) {
  $('channel-form').reset(); $('id').value = c?.id || ''; $('version').value = c?.version || '';
  $('editor-title').textContent = c ? '编辑渠道' : '新增已上线渠道';
  for (const [id, field] of [['url','base_url'],['name','name'],['scope','scope'],['note','note']]) $(id).value = c?.[field] || '';
  $('multiplier').value = c?.multiplier ?? ''; $('state').value = c?.status || 'online'; $('enabled').checked = c ? c.enabled : true;
  $('key').value = ''; $('key').required = !c; $('form-error').textContent = ''; $('editor').showModal();
}
$('add').addEventListener('click', () => open()); $('close').addEventListener('click', () => $('editor').close());
$('editor').addEventListener('close', () => { $('key').value = ''; });
$('search').addEventListener('input', render); $('status-filter').addEventListener('change', render);
$('refresh').addEventListener('click', () => {
  refresh().catch(e => $('message').textContent = e.message);
  if ($('source-inventory').open) loadSourceInventory();
});
$('channel-form').addEventListener('submit', async event => {
  event.preventDefault(); $('save').disabled = true; $('form-error').textContent = '';
  const id = $('id').value;
  const body = {name:$('name').value.trim(), base_url:$('url').value.trim(), api_key:$('key').value.trim(),
    multiplier:Number($('multiplier').value), scope:$('scope').value.trim(), note:$('note').value.trim(),
    status:$('state').value, enabled:$('enabled').checked, version:Number($('version').value) || null};
  try { await Workbench.api(`/api/registry/channels${id ? `/${id}` : ''}`, {method:id ? 'PUT' : 'POST', body:JSON.stringify(body)});
    $('key').value = ''; $('editor').close(); await refresh(); $('message').textContent = '渠道已保存，各测试工具共用。';
  } catch (e) { $('form-error').textContent = e.message; } finally { body.api_key = ''; $('save').disabled = false; }
});
$('import').addEventListener('click', async () => {
  const text = $('import-text').value.trim(); if (!text) return;
  $('import').disabled = true;
  try { const result = await Workbench.api('/api/registry/import', {method:'POST', body:JSON.stringify({text})});
    $('import-text').value = ''; $('import-status').textContent = `已记录 ${result.added} 条，跳过重复 ${result.skipped} 条。`; await refresh();
  } catch (e) { $('import-status').textContent = e.message; } finally { $('import').disabled = false; }
});
ModelCoverage.onChange = render;
ModelCoverage.onRefresh = refresh;
window.addEventListener('registry-channels-updated', () => refresh().catch(e => { $('message').textContent = e.message; }));
refresh().catch(e => { $('message').textContent = e.message; });

let sourceInventory;
function renderInventory() {
  const query = $('inventory-search').value.trim().toLowerCase();
  const rows = sourceInventory.channels.filter(c =>
    [c.name, c.base_url, ...c.groups.map(g => g.name)].join(' ').toLowerCase().includes(query));
  $('inventory-status').textContent = sourceInventory.updated_at
    ? `更新于 ${sourceInventory.updated_at} · ${sourceInventory.channels.length} 个启用渠道 · 当前显示 ${rows.length} 个。倍率按名称中的 x、倍或折换算，未标注的需核实。`
    : '尚未导入从库清单。';
  $('inventory-list').replaceChildren(...rows.map(c => {
    const item = document.createElement('details');
    item.append(Workbench.node('summary', `#${c.id} ${c.name} · ${c.groups.length} 个倍率分组 · 同 URL 合并 ${c.source_ids.length} 条来源记录`),
      Workbench.node('p', c.base_url));
    for (const g of c.groups) {
      const line = Workbench.node('div', '', 'actions');
      const matches = channels.filter(channel => channel.base_url === c.base_url
        && Number(channel.multiplier) === Number(g.multiplier)
        && String(channel.scope || '').toLowerCase() === String(g.family || g.name).toLowerCase());
      const fill = existing => {
        open(existing);
        $('name').value = c.name;
        $('url').value = c.base_url;
        $('scope').value = g.family || g.name;
        $('multiplier').value = g.multiplier ?? '';
        $('state').value = existing ? 'online' : 'recorded';
        $('form-error').textContent = existing ? '已找到现有 Eval 记录，保存后会标记为已上线并保留原 Key。' : '';
      };
      const button = Workbench.node('button', matches.length === 1 ? '配置并上线' : '新增测试连接', 'secondary');
      button.addEventListener('click', () => fill(matches.length === 1 ? matches[0] : null));
      line.append(Workbench.node('span', `${g.family || '未标注家族'} · ${g.multiplier == null ? '倍率待核实' : g.multiplier + 'x'} · ${g.name}`), button);
      if (matches.length > 1) {
        const select = document.createElement('select');
        select.setAttribute('aria-label', '选择同地址的现有 Eval 账号');
        select.append(new Option('请选择已有账号', ''));
        for (const match of matches) select.append(new Option(`#${match.id} ${match.name}`, String(match.id)));
        const edit = Workbench.node('button', '配置所选账号', 'secondary');
        edit.disabled = true;
        select.addEventListener('change', () => { edit.disabled = !select.value; });
        edit.addEventListener('click', () => {
          const selected = matches.find(match => String(match.id) === select.value);
          if (selected) fill(selected);
        });
        line.append(select, edit);
      }
      item.append(line);
    }
    return item;
  }));
}
let inventoryLoad = 0;
async function loadSourceInventory() {
  const request = ++inventoryLoad;
  try {
    const result = await Workbench.api('/api/registry/source-inventory');
    if (request !== inventoryLoad) return;
    sourceInventory = result;
    renderInventory();
  } catch (error) { if (request === inventoryLoad) $('inventory-status').textContent = error.message; }
}
$('source-inventory').addEventListener('toggle', () => {
  if ($('source-inventory').open) loadSourceInventory();
});
$('inventory-search').addEventListener('input', () => { if (sourceInventory) renderInventory(); });
