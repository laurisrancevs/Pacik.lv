const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

(async () => {
    const browser = await chromium.launch({ executablePath: process.env.PACIK_CHROMIUM_PATH });
    try {
        for (const width of [390, 1280]) {
            const page = await browser.newPage({ viewport: {width, height: 800} });
            let calls = [];
            await page.route("https://www.gstatic.com/**", route => route.abort());
            await page.route("https://pacik-address-api-581028202745.europe-west1.run.app/**", async route => {
                const url = new URL(route.request().url());
                if (url.pathname === "/search") {
                    return route.fulfill({ json: { results: [{address: "Testa iela 1, Rīga, LV-1001"}] } });
                }
                calls.push(Object.fromEntries(url.searchParams));
                if (url.searchParams.get("property_type") === "Komercīpašums") {
                    return route.fulfill({ status: 422, json: { detail: {code: "unsupported_property_type"} } });
                }
                return route.fulfill({ json: {estimated_min: 100000, estimated_max: 120000, comparable_count: 7} });
            });
            await page.goto("file://" + path.resolve("index.html"));
            assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
            for (const type of ["Dzīvoklis", "Privātmāja", "Zeme", "Komercīpašums"]) {
                await page.locator("#address").fill("Testa iela");
                await page.locator("#addressSuggestions div").click();
                await page.getByText("Uzzināt vērtību →", {exact: true}).first().click();
                await page.locator("#propertyType").selectOption(type);
                await page.locator("#area").fill(type === "Zeme" ? "800" : "100");
                if (type !== "Zeme") await page.locator("#condition").selectOption("Labs");
                if (type === "Privātmāja") await page.locator("#valuationPlot").fill("800");
                if (type === "Zeme") await page.locator("#valuationLandUse").fill("0600");
                await page.getByRole("button", {name: "Turpināt", exact: true}).click();
                await page.locator("#name").fill("Testa lietotājs");
                await page.locator("#phone").fill("20000000");
                await page.locator("#email").fill("pacik@example.test");
                const before = calls.length;
                await page.evaluate(() => {
                    window.savePacikSubmission = async () => { throw new Error("Write failed"); };
                });
                await page.locator("#valuationSubmit").click();
                await page.locator("#submissionError").waitFor({state: "visible"});
                assert.equal(calls.length, before);
                await page.evaluate(() => {
                    window.savePacikSubmission = async () => "test-id";
                    window.savePacikConsultation = async id => { window.consultedId = id; };
                    window.savePacikSellingIntent = async (id, intent) => { window.savedIntent = [id, intent]; };
                });
                await page.locator("#valuationSubmit").click();
                const consultation = page.locator("#consultationButton");
                await consultation.waitFor({state: "visible"});
                assert.equal(calls.length, before + 1);
                assert.equal(calls.at(-1).city, "Rīga");
                assert.equal(calls.at(-1).property_type, type);
                if (type === "Privātmāja") assert.equal(calls.at(-1).land_area, "800");
                if (type === "Zeme") assert.equal(calls.at(-1).land_use_code, "0600");
                if (type === "Komercīpašums") assert(await page.locator("#valuationError").isVisible());
                await page.getByRole("button", {name: "Tikai interesējos", exact: true}).click();
                await page.getByText("Tava izvēle ir saglabāta.").waitFor();
                assert.deepEqual(await page.evaluate(() => window.savedIntent), ["test-id", "Tikai interesējos"]);
                await consultation.click();
                await page.getByRole("button", {name: "Konsultācija pieteikta"}).waitFor();
                assert.equal(await page.evaluate(() => window.consultedId), "test-id");
                await page.locator("#pacikWizardClose").click();
            }
            console.log("PASS", width, "px, 4 form paths, write failures and consultation");
            await page.close();
        }
    } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
