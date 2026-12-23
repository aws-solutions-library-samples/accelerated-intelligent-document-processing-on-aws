// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Display-only redaction for product demos (.claude/skills/product-demo/SKILL.md).
// Install it with the chrome-devtools MCP `evaluate_script` tool, passing this file as
// `sourcePath`, once after every full page load and before `ux_recorder.py resume`.
// It rewrites what the page shows, never what it stores:
//   - every email address becomes user@example.com (the signed-in user in the header,
//     owners and reviewers in tables)
//   - the 12-digit account id inside any ARN becomes 111122223333, AWS's documented
//     placeholder
// A MutationObserver keeps applying both as the page re-renders. A full reload
// removes it, so install it again after one and check a screenshot before recording.
() => {
  if (window.__demoRedact) return 'already';
  const rules = [
    [/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, 'user@example.com'],
    [/(arn:aws[\w-]*:[\w-]+:[\w-]*:)\d{12}(?=:)/g, (_m, prefix) => `${prefix}111122223333`],
  ];
  const apply = (s) => rules.reduce((acc, [re, rep]) => acc.replace(re, rep), s);
  const fix = (node) => {
    if (!node || !(node instanceof Node)) return;
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    let n;
    while ((n = walker.nextNode())) {
      if (n.nodeValue === 'user@example.com') continue;
      const next = apply(n.nodeValue);
      if (next !== n.nodeValue) n.nodeValue = next;
    }
    document.querySelectorAll('input, textarea').forEach((el) => {
      const next = apply(el.value);
      if (next !== el.value) el.value = next;
    });
  };
  fix(document.body);
  const obs = new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.type === 'characterData') fix(m.target.parentNode);
      m.addedNodes.forEach((a) => fix(a.nodeType === 3 ? a.parentNode : a));
    }
  });
  obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  window.__demoRedact = obs;
  return 'installed';
}
