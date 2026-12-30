// A real app keeps a person's column choice. A rule that saves one must give it back, and a rule that
// wants a fresh session must start without one: this clears it through the list's own Reset button.
async function resetColumns(browser, base, path) {
    const page = await browser.newPage({viewport: {width: 1366, height: 900}});
    try {
        await page.goto(base + path);
        const summary = page.locator('summary', {hasText: /Columns/}).first();
        if (await summary.count()) {
            await summary.click();
            const reset = page.locator('button[name="reset"]').first();
            if (await reset.count()) { await reset.click(); await page.waitForLoadState('networkidle'); }
        }
    } finally { await page.close(); }
}
module.exports = {resetColumns};
