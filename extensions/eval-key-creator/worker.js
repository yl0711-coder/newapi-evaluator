chrome.action.onClicked.addListener(async tab => {
  const url = chrome.runtime.getURL('panel.html') + '#' + tab.id;
  const [existing] = await chrome.tabs.query({url: chrome.runtime.getURL('panel.html') + '*'});
  if (existing) {
    await chrome.windows.update(existing.windowId, {focused:true});
    return;
  }
  await chrome.windows.create({url, type:'popup', width:480, height:710, focused:true});
});
