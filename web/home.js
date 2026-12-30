(async () => {
  const data = await Workbench.ready;
  const {channels} = await Workbench.api('/api/registry/channels');
  document.querySelector('#channel-count').textContent = `${channels.length} 条连接记录 · ${channels.filter(x => x.status === 'online').length} 条已标记上线`;
  if (data.mode === 'all') {
    const link = Workbench.node('a', 'AI 接口 · OpenAPI', 'button');
    link.href = '/api/ai/v1/openapi.json';
    document.querySelector('#features').before(link);
  }
  const descriptions = {
    'token-usage':'配置可信双端参照，每半小时检查输入 Token 用量；查看结论、主动复测及 Monitor 结果事件。',
    fullblood:'每半小时依次检查鹈鹕、随机骑乘和糖果题。按渠道与模型查看画作、答案和七天记录。',
    'integrity':'手动 HLwY / KBF 异步复核、官方账号白名单证据分析；结果仅作行为线索。',
    'protocol-admission':'获取上游模型列表，选择模型检测 Chat Completions、Responses 和 Claude Messages，查看各协议的支持情况。',
    'image-quality':'用 GPT Images 或 Gemini 原生接口生图。可手填模型，增加渠道并发生成，并排看图和评分。',
    'volcengine-admission':'一次性检查火山方舟新 Key，按所选图片和视频模型生成样片；先预览费用，查看权限、耗时与脱敏报告。',
    diagnosis:'根据 Token、耗时、HTTP 状态与流式标记生成合成请求，做小样本单因素对照并导出排查报告。',
    admission:'临时填写候选端，选择库中的参照端。首轮预热、同题成对评测，查看能力证据、相对速度与异常归因。',
    stability:'按指定时刻检查选中的模型端点，保存每轮结果，按需发送飞书通知。',
    reasoning:'单渠道 5 题非流式测试，查看最终答案、可见推理、截断信号和原始响应。',
    capacity:'单号、号池、网关、长任务与故障注入五种模式；默认使用本地 Mock，支持三路实时负载推子。',
  };
  for (const [index, feature] of data.features.entries()) {
    const card = Workbench.node('a', '', 'panel'); card.href = feature.url;
    card.append(Workbench.node('p', String(index + 1).padStart(2, '0'), 'eyebrow'), Workbench.node('h2', feature.name), Workbench.node('p', descriptions[feature.id], 'muted'), Workbench.node('span', '打开测试工具'));
    document.querySelector('#features').append(card);
  }
  if (!data.features.length) document.querySelector('#status').textContent = '当前仅启动公共渠道管理。';
})().catch(error => { document.querySelector('#status').textContent = error.message; });
