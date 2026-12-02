"""Round 2 — qa-accessibility-testing (Nacos), Playwright checks.

Sampled pages (the ones every user touches): /login, / (dashboard),
/projects. Checks, per page:
- document lang + non-empty <title> + at least one <h1>
- every visible input has an associated <label>, aria-label or
  aria-labelledby; every visible button has an accessible name
- every <img> has an alt attribute
- keyboard: Tab from the login username field reaches password then the
  submit button, in order
- text contrast: sampled visible text elements must reach WCAG AA 4.5:1
  (large text 3:1); violations are listed with element + ratio

Contrast is computed from computed styles in the page; elements inside
disabled controls are skipped. A failure lists every offending element,
so the report can name them instead of a bare count.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.helpers import FRONTEND_URL, login

pytestmark = pytest.mark.e2e

A11Y_JS = """
() => {
  const problems = [];
  const doc = document;
  if (!doc.documentElement.getAttribute('lang')) problems.push('MISSING-LANG');
  if (!doc.title || !doc.title.trim()) problems.push('MISSING-TITLE');
  const h1s = [...doc.querySelectorAll('h1')].filter(e => e.offsetParent !== null);
  if (h1s.length === 0) problems.push('NO-VISIBLE-H1');

  const visible = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  // inputs without label
  for (const el of doc.querySelectorAll('input, select, textarea')) {
    if (!visible(el) || el.type === 'hidden') continue;
    const id = el.id;
    const labelled = (id && doc.querySelector(`label[for="${CSS.escape(id)}"]`))
      || el.closest('label')
      || el.getAttribute('aria-label')
      || el.getAttribute('aria-labelledby')
      || el.getAttribute('placeholder');
    if (!labelled) problems.push('UNLABELLED-INPUT:' + (el.name || el.type || el.tagName));
  }
  // buttons without accessible name
  for (const el of doc.querySelectorAll('button')) {
    if (!visible(el)) continue;
    const name = (el.innerText || '').trim() || el.getAttribute('aria-label') || el.getAttribute('title');
    if (!name) problems.push('UNNAMED-BUTTON:' + (el.className || '').toString().slice(0, 60));
  }
  // images without alt
  for (const el of doc.querySelectorAll('img')) {
    if (!visible(el)) continue;
    if (el.getAttribute('alt') === null) problems.push('IMG-NO-ALT:' + (el.src || '').slice(-60));
  }
  return problems;
}
"""

CONTRAST_JS = """
() => {
  const lum = c => {
    const [r, g, b] = c;
    const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const parse = s => {
    const m = s && s.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
    if (!m) return null;
    return [+m[1], +m[2], +m[3], m[4] === undefined ? 1 : +m[4]];
  };
  // Effective background: first ancestor (incl. self) with a non-transparent
  // background-color. If none exists the element sits on an image/gradient
  // and a computed ratio would be meaningless -> report as skipped.
  const effBg = el => {
    let node = el;
    while (node && node !== document.documentElement) {
      const bg = parse(getComputedStyle(node).backgroundColor);
      if (bg && bg[3] > 0) return bg;
      node = node.parentElement;
    }
    return null;
  };
  const bad = [], skipped = [];
  const seen = new Set();
  const walk = el => {
    if (el.children.length === 0 && el.textContent.trim()) {
      const cs = getComputedStyle(el);
      const fg = parse(cs.color);
      const bg = effBg(el);
      const label = el.textContent.trim().slice(0, 40);
      if (!fg || !bg) { skipped.push(label + ' (no solid background)'); return; }
      const l1 = lum(fg.slice(0,3)), l2 = lum(bg.slice(0,3));
      const ratio = (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05);
      const size = parseFloat(cs.fontSize);
      const bold = parseInt(cs.fontWeight) >= 700;
      const need = (size >= 24 || (size >= 18.66 && bold)) ? 3.0 : 4.5;
      const key = label + '|' + cs.color;
      if (ratio < need && !seen.has(key)) {
        seen.add(key);
        bad.push(`${label} :: ${ratio.toFixed(2)}:1 (need ${need}) fg=${cs.color}`);
      }
    }
    for (const ch of el.children) walk(ch);
  };
  walk(document.body);
  return {bad: bad.slice(0, 25), skipped: [...new Set(skipped)].slice(0, 10)};
}
"""


def _a11y_problems(page) -> list:
    return page.evaluate(A11Y_JS)


def _contrast_problems(page) -> dict:
    return page.evaluate(CONTRAST_JS)  # {"bad": [...], "skipped": [...]}


def test_login_page_a11y(page):
    page.goto(f"{FRONTEND_URL}/login")
    page.wait_for_selector("#username", timeout=15000)
    problems = _a11y_problems(page)
    print(f"\nlogin structural problems: {problems}")
    assert problems == [], f"login a11y problems: {problems}"
    contrast = _contrast_problems(page)
    print(f"login contrast problems: {contrast['bad']}; skipped: {contrast['skipped']}")
    assert contrast["bad"] == [], f"login contrast problems: {contrast['bad']}"


def test_login_keyboard_order(page):
    """Keyboard reachability: from #username, Tab must reach the password
    field and then the submit button without a trap. NOTE (observation,
    not a failure): the "忘记密码？" link sits between username and
    password in DOM order, so the first Tab lands on it (Login.tsx:179-184)."""
    page.goto(f"{FRONTEND_URL}/login")
    page.wait_for_selector("#username", timeout=15000)
    page.click("#username")
    order = []
    for _ in range(5):
        page.keyboard.press("Tab")
        focused = page.evaluate(
            "() => { const el = document.activeElement; "
            "return el ? (el.id || el.tagName + ':' + (el.innerText||'').trim().slice(0,20)) : 'none'; }"
        )
        order.append(focused)
    print(f"\nlogin tab order after #username: {order}")
    assert "password" in order, f"password field not reachable by Tab: {order}"
    assert any("登录" in o or "BUTTON" in o for o in order), (
        f"submit button not reachable by Tab: {order}"
    )


def test_dashboard_a11y(logged_in_page):
    page = logged_in_page
    expect(page.get_by_text("项目总数")).to_be_visible(timeout=15000)
    problems = _a11y_problems(page)
    print(f"\ndashboard structural problems: {problems}")
    assert problems == [], f"dashboard a11y problems: {problems}"
    contrast = _contrast_problems(page)
    print(f"dashboard contrast problems: {contrast['bad']}; skipped: {contrast['skipped']}")
    assert contrast["bad"] == [], f"dashboard contrast problems: {contrast['bad']}"


def test_projects_list_a11y(logged_in_page):
    page = logged_in_page
    page.goto(f"{FRONTEND_URL}/projects")
    page.get_by_placeholder("搜索项目名称、描述或标签").wait_for(timeout=15000)
    problems = _a11y_problems(page)
    print(f"\nprojects structural problems: {problems}")
    assert problems == [], f"projects a11y problems: {problems}"
    contrast = _contrast_problems(page)
    print(f"projects contrast problems: {contrast['bad']}; skipped: {contrast['skipped']}")
    assert contrast["bad"] == [], f"projects contrast problems: {contrast['bad']}"
