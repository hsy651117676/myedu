/**
 * 行政区划 embed 通信 & 通用交互工具
 * this: myedu/static/js/region-embed.js
 * 被所有含 iframe 区划树的页面复用
 */
(function (global) {
  'use strict';

  const MSG = {
    REGION_CLICK: 'region-click',
    TREE_DATA: 'region-tree-data',
    TREE_READY: 'region-tree-ready',
    TREE_READY_MANAGE: 'tree-ready',
    DATA_LOADED: 'data-loaded',
    NODE_CLICK: 'node-click',
    CLEAR_CURRENT: 'clear-current',
    REFRESH: 'refresh',
    REFRESH_ALL: 'refresh-all',
    REFRESH_NODE: 'refresh-node',
    SET_VALUE: 'set-value',
    FILTER: 'filter',
    TOGGLE_INACTIVE: 'toggle-inactive',
  };
  const postToFrame = (frameId, payload) => {
    const frame = document.getElementById(frameId);
    if (!frame || !frame.contentWindow) return;
    // 强行深拷贝，彻底解决 Vue Proxy 无法被 postMessage 克隆的问题
    let safeData;
    try {
      safeData = JSON.parse(JSON.stringify(payload));
    } catch (e) {
      console.error("postToFrame 序列化失败", payload);
      return;
    }
    frame.contentWindow.postMessage(safeData, window.location.origin);
  };
  const onFrameMessage = (frameId, handler) => {
    const listener = (event) => {
      if (event.origin !== window.location.origin) return;
      const frame = document.getElementById(frameId);
      if (!frame || event.source !== frame.contentWindow) return;
      handler(event.data || {});
    };
    window.addEventListener('message', listener);
    return () => window.removeEventListener('message', listener);
  };

  const mergeTreeNodes = (map, nodes) => {
    (nodes || []).forEach((n) => {
      const v = n.value !== undefined ? n.value : n.id;
      map[v] = {
        id: v,
        label: n.label,
        fullName: n.fullName || n.name_all || n.label,
        level: n.level,
      };
    });
    return map;
  };

  const initDrag = (opt) => {
    const { barId, panelId, parentId, min = 200, maxRatio = 0.6, useWidth = true } = opt;
    const bar = document.getElementById(barId);
    const panel = document.getElementById(panelId);
    if (!bar || !panel) return () => {};
    const parent = parentId ? document.getElementById(parentId) : panel.parentElement;
    if (!parent) return () => {};

    const onDown = (e) => {
      e.preventDefault();
      const startX = e.clientX;
      const startW = panel.offsetWidth;
      const parentW = parent.offsetWidth;
      document.body.classList.add('is-resizing');

      const onMove = (ev) => {
        let w = startW + (ev.clientX - startX);
        const max = parentW * maxRatio;
        if (w < min) w = min;
        if (w > max) w = max;
        if (useWidth) {
          panel.style.width = w + 'px';
          panel.style.flex = 'none';
        } else {
          panel.style.flex = `0 0 ${w}px`;
        }
      };
      const onUp = () => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        document.body.classList.remove('is-resizing');
      };
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    };

    bar.addEventListener('mousedown', onDown);
    return () => bar.removeEventListener('mousedown', onDown);
  };

  const request = async (url, config = {}) => {
    const res = await axios(url, config);
    const body = res.data;
    if (body && body.code === 0) return body;
    const msg = (body && body.msg) || '请求失败';
    throw Object.assign(new Error(msg), { code: body && body.code, body });
  };

  global.RegionEmbed = {
    MSG, postToFrame, onFrameMessage, mergeTreeNodes, initDrag, request,
  };
})(window);
