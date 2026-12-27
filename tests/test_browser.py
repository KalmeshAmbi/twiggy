from pathlib import Path
from uuid import uuid4

import pytest
from playwright.async_api import async_playwright, expect

pytestmark = [pytest.mark.integration, pytest.mark.browser]


async def signup(page, base_url):
    await page.goto(base_url)
    await expect(page.locator(".restaurant").first).to_be_visible()
    await page.get_by_role("button", name="Sign in", exact=True).click()
    await page.get_by_role("textbox", name="Email").fill(f"browser-{uuid4()}@example.test")
    await page.get_by_label("Password").fill("test-browser-password")
    await page.get_by_role("button", name="Create account", exact=True).click()
    await expect(page.locator("#account")).to_be_hidden()
    await expect(page.locator("#city-label")).to_have_text("Bengaluru")
    await expect(page.locator("#profile-link")).to_have_text("Profile")
    await expect(page.locator(".restaurant").first).to_be_visible()


async def test_signup_to_delivery_and_responsive_widths(base_url, test_db):
    evidence = Path("evidence")
    evidence.mkdir(exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 1440, "height": 920})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await signup(page, base_url)
        await expect(
            page.get_by_role("heading", name="What are you craving today?")
        ).to_be_visible()
        for width in [1440, 1024, 768, 390, 375]:
            await page.set_viewport_size({"width": width, "height": 900})
            assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            await page.screenshot(path=evidence / f"twiggy-{width}.png")
        await page.get_by_role("button", name="Genie", exact=True).click()
        await expect(page.locator("#composer")).to_be_visible()
        await page.get_by_role("button", name="Explore", exact=True).click()
        await page.locator("#search").scroll_into_view_if_needed()
        await page.get_by_role("searchbox", name="Search dishes").fill(
            "Chaat Hub 1 Mysore Masala Dosa"
        )
        await page.get_by_role("button", name="Search", exact=True).click()
        await page.get_by_role("button", name="Add Mysore Masala Dosa", exact=True).first.click()
        await expect(page.locator("#cart")).to_be_visible()
        await page.get_by_role("button", name="Review order").click()
        await expect(page.get_by_role("heading", name="Review your order")).to_be_visible()
        await expect(page.locator("#checkout-content")).to_contain_text(
            "Delivery to Central Bengaluru"
        )
        await page.get_by_role("button", name="Confirm order", exact=True).click()
        await expect(page.get_by_role("heading", name="Delivery status")).to_be_visible()
        await expect(page.locator("#track-content .status")).to_have_text(
            "delivered", timeout=65000
        )
        await page.screenshot(path=evidence / "twiggy-delivered-375.png")
        assert not errors
        await browser.close()
