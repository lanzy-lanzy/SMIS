const { chromium } = require('playwright');
const path = require('path');

(async () => {
    const browser = await chromium.launch();
    const sizes = [
        { name: 'desktop', width: 1440, height: 900 },
        { name: 'wide', width: 1920, height: 1080 },
        { name: 'laptop', width: 1280, height: 720 },
        { name: 'tablet', width: 900, height: 1200 },
        { name: 'mobile', width: 390, height: 844 },
    ];
    for (const s of sizes) {
        const context = await browser.newContext({ viewport: { width: s.width, height: s.height }, deviceScaleFactor: 1 });
        const page = await context.newPage();
        await page.goto('http://127.0.0.1:8899/accounts/login/', { waitUntil: 'networkidle' });
        await page.waitForTimeout(900);
        await page.screenshot({ path: path.join(__dirname, 'pretty-' + s.name + '.png') });
        const info = await page.evaluate(() => {
            const card = document.querySelector('.login-card').getBoundingClientRect();
            return {
                scrollH: document.documentElement.scrollHeight,
                clientH: document.documentElement.clientHeight,
                card: { y: +card.y.toFixed(1), h: +card.height.toFixed(1), w: +card.width.toFixed(1) },
                centerDelta: +((card.top + card.bottom) / 2 - innerHeight / 2).toFixed(1),
            };
        });
        console.log(s.name, JSON.stringify(info));
        await context.close();
    }
    await browser.close();
})();
