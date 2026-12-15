"use strict";

const path = require("node:path");
const os = require("node:os");
const fs = require("node:fs/promises");
const { randomUUID } = require("node:crypto");
const { createInterface } = require("node:readline");

// WBSM_BROWSER_SESSION_V1
function webUrl(target) {
    const url = new URL(target);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) {
        throw new Error("Provide an HTTP(S) URL without embedded credentials.");
    }
    return url.href;
}

async function checkEnabled(runtime) {
    const stopped = await fs.stat(path.join(runtime, "stopped")).then(() => true, (error) => {
        if (error.code !== "ENOENT") throw error;
        return false;
    });
    if (stopped) throw new Error("WBSM browser automation is stopped.");
}

async function run(runtime, executable, target, profile) {
    if (target) {
        await checkEnabled(runtime);
    }
    const { chromium } = require(path.join(runtime, "playwright", "package"));
    const options = {
        executablePath: executable,
        headless: true,
        timeout: 20000,
    };
    if (profile && (!target || !/^[a-z0-9][a-z0-9_-]{0,63}$/i.test(profile))) {
        throw new Error("Use a named WBSM profile with a target URL. Use up to 64 letters, digits, underscores or hyphens.");
    }
    if (target === "--session") return session(chromium, options, profile, runtime);
    const url = target ? webUrl(target) : "about:blank";
    if (profile) {
        const profilePath = path.join(os.homedir(), "WBSM-Browser-Profiles", "profile-" + profile.toLowerCase());
        const context = await chromium.launchPersistentContext(profilePath, options);
        try {
            await visit(context.pages()[0] ?? await context.newPage(), url, true);
        } finally {
            await context.close();
        }
        return;
    }
    const browser = await chromium.launch(options);
    try {
        await visit(await browser.newPage(), url, Boolean(target));
    } finally {
        await browser.close();
    }
}

async function visit(page, url, screenshot) {
    await page.goto(url, { timeout: screenshot ? 30000 : 5000 });
    if (screenshot) {
        console.log(await saveScreenshot(page));
    }
}

async function artifact(prefix, extension) {
    const runId = process.env.WBSM_RUN_ID;
    const runFolder = process.env.WBSM_ARTIFACT_DIR;
    const associated = Boolean(runId && /^[a-f0-9]{32}$/.test(runId) && runFolder
        && path.isAbsolute(runFolder) && path.basename(runFolder) === runId);
    const folder = associated ? runFolder : path.join(os.homedir(), "WBSM-Screenshots");
    await fs.mkdir(folder, { recursive: true });
    const filename = prefix + "-" + randomUUID() + extension;
    const output = path.join(folder, filename);
    const sftpPath = associated ? output.split(path.sep).join("/") : "WBSM-Screenshots/" + filename;
    return { path: output, sftpPath };
}

async function saveScreenshot(page) {
    const output = await artifact("screenshot", ".png");
    await page.screenshot({ path: output.path, timeout: 15000 });
    return output.path;
}

async function session(chromium, options, profile, runtime) {
    const browser = profile ? null : await chromium.launch(options);
    try {
        const context = profile
            ? await chromium.launchPersistentContext(path.join(
                os.homedir(), "WBSM-Browser-Profiles", "profile-" + profile.toLowerCase()), options)
            : await browser.newContext();
        try {
            await serve(context, runtime);
        } finally {
            await context.close();
        }
    } finally {
        if (browser) await browser.close();
    }
}

async function serve(context, runtime) {
    context.setDefaultTimeout(15000);
    let page = context.pages()[0] ?? await context.newPage();
    const ids = new WeakMap();
    const httpStatus = new WeakMap();
    let nextId = 1;
    function track(tab) {
        ids.set(tab, nextId++);
        tab.on("response", (response) => {
            const request = response.request();
            if (!request.isNavigationRequest()) return;
            try {
                if (request.frame() === tab.mainFrame()) {
                    httpStatus.set(tab, { url: response.url(), status: response.status() });
                }
            } catch {
                // A navigation can start before its frame is available.
            }
        });
    }
    context.pages().forEach(track);
    context.on("page", track);

    async function state() {
        const url = page.url();
        const response = httpStatus.get(page);
        return { page: ids.get(page), finalUrl: url, title: await page.title(),
            httpStatus: response?.url === url ? response.status : null };
    }

    const input = createInterface({ input: process.stdin, crlfDelay: Infinity, terminal: false });
    console.log(JSON.stringify({ status: "ready", protocol: 1 }));
    try {
        for await (const line of input) {
            let request;
            let stage = "request";
            try {
                request = JSON.parse(line);
                const { action, selector } = request;
                const element = () => {
                    if (typeof selector !== "string" || !selector.trim()) throw new Error("Provide a selector.");
                    return page.locator(selector);
                };
                stage = action;
                let result;
                switch (action) {
                    case "goto": await page.goto(webUrl(request.url), { timeout: 30000 }); break;
                    case "inspect": result = { ...await state(), snapshot: (await page.locator("body").ariaSnapshot()).slice(0, 24000) }; break;
                    case "click": await element().click(); break;
                    case "fill": await element().fill(request.value); break;
                    case "select": await element().selectOption(request.value); break;
                    case "wait": await element().waitFor({ state: "visible" }); break;
                    case "upload":
                        if (typeof request.path !== "string" || !path.isAbsolute(request.path)) {
                            throw new Error("Provide an absolute path to the selected upload file.");
                        }
                        await element().setInputFiles(request.path);
                        break;
                    case "download": {
                        const target = element();
                        await target.waitFor({ state: "visible" });
                        const [download] = await Promise.all([page.waitForEvent("download"), target.click()]);
                        const extension = path.extname(download.suggestedFilename());
                        result = await artifact("download", /^\.[a-z0-9]{1,12}$/i.test(extension) ? extension : "");
                        await download.saveAs(result.path);
                        break;
                    }
                    case "tabs":
                        result = await Promise.all(context.pages().map(async (tab) => ({
                            page: ids.get(tab), url: tab.url(), title: await tab.title(),
                        })));
                        break;
                    case "new-tab": page = await context.newPage(); break;
                    case "use-tab": {
                        const target = context.pages().find((tab) => ids.get(tab) === request.page);
                        if (!target) throw new Error("Tab not found. List tabs first.");
                        page = target;
                        break;
                    }
                    case "capture": {
                        stage = "browser-status";
                        await checkEnabled(runtime);
                        stage = "page-verification";
                        if (!request.expectedUrl && !request.expectedTitle && !selector) {
                            throw new Error("Specify expectedUrl, expectedTitle or a visible selector.");
                        }
                        if (selector) await element().waitFor({ state: "visible" });
                        const observed = await state();
                        if ((request.expectedUrl && observed.finalUrl !== webUrl(request.expectedUrl)) ||
                            (request.expectedTitle && !observed.title.includes(request.expectedTitle))) {
                            console.log(JSON.stringify({ id: request.id, ok: false, stage, observed,
                                error: "The current page does not match the expected page." }));
                            continue;
                        }
                        stage = "capture";
                        const output = await artifact("screenshot", ".png");
                        if (request.captureSelector) {
                            await page.locator(request.captureSelector).screenshot({ path: output.path });
                        } else {
                            await page.screenshot({ path: output.path });
                        }
                        result = { ...observed, screenshotPath: output.path, sftpPath: output.sftpPath,
                            capturedAt: new Date().toISOString() };
                        break;
                    }
                    case "close":
                        console.log(JSON.stringify({ id: request.id, ok: true }));
                        return;
                    default: throw new Error("Unknown browser action.");
                }
                console.log(JSON.stringify({ id: request.id, ok: true, result: result ?? await state() }));
            } catch (error) {
                const detail = stage === "fill" ? "Unable to fill the selected control." : error.message;
                console.log(JSON.stringify({ id: request?.id, ok: false, stage, error: detail }));
            }
        }
    } finally {
        input.close();
    }
}

run(...process.argv.slice(2)).catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
});
