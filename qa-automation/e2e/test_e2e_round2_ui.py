"""Round 2 — qa-ui-automation-testing (Nacos).

New UI flows not covered by the existing suites (the full business chain
login -> project -> requirement -> case -> plan -> execution -> defect
already lives in test_e2e_full_chain.py and is run as evidence alongside
this file):
- project list search actually filters by name (typing alone is not
  proof; the list must change)
- clearing the search restores the full list
- the login form rejects a wrong password in the UI with a visible error
  (API-level 401 alone does not prove the UI surfaces it)
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from e2e.helpers import FRONTEND_URL, login, logout, uniq

pytestmark = pytest.mark.e2e


def test_project_search_filters_list(logged_in_page, make_project):
    page = logged_in_page
    proj = make_project()
    name = proj["project_name"]
    page.goto(f"{FRONTEND_URL}/projects")
    page.get_by_placeholder("搜索项目名称、描述或标签").wait_for(timeout=15000)

    search = page.get_by_placeholder("搜索项目名称、描述或标签")
    search.fill(name)
    page.get_by_role("button", name="搜索").click()
    expect(page.get_by_text(name).first).to_be_visible(timeout=15000)

    # A name that matches nothing must empty the list rows.
    search.fill("zz-no-such-project-zz")
    page.get_by_role("button", name="搜索").click()
    page.wait_for_timeout(1500)
    assert page.get_by_text(name).count() == 0, "search for nonsense still shows the project"

    # Clearing restores the project.
    search.fill("")
    page.get_by_role("button", name="搜索").click()
    expect(page.get_by_text(name).first).to_be_visible(timeout=15000)


def test_wrong_password_error_visible_in_ui(page):
    page.goto(f"{FRONTEND_URL}/login")
    page.wait_for_selector("#username", timeout=15000)
    page.fill("#username", "admin")
    page.fill("#password", "wrong-password-123")
    page.get_by_role("button", name="登录").click()
    # Any visible error text near the form counts; the exact copy is not
    # part of the contract, the surfacing is.
    error = page.locator("text=错误").or_(page.locator("text=失败")).or_(
        page.locator("text=不正确")
    ).or_(page.locator(".ant-message-error")).or_(page.locator(".ant-form-item-explain-error"))
    expect(error.first).to_be_visible(timeout=10000)
    assert "/login" in page.url, f"wrong password navigated away to {page.url}"


def test_create_project_button_opens_dialog(logged_in_page):
    """A visible primary action that does nothing is a real defect class:
    the '新建项目' entry must open the creation form."""
    page = logged_in_page
    page.goto(f"{FRONTEND_URL}/projects")
    page.get_by_placeholder("搜索项目名称、描述或标签").wait_for(timeout=15000)
    page.get_by_role("button", name="新建项目").click()
    expect(page.get_by_placeholder("例如：支付链路回归测试")).to_be_visible(
        timeout=10000
    )
