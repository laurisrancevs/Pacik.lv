/* PACIK.LV cookie consent + Google Analytics 4 / Google Ads measurement.
 * Nothing from Google is loaded until the visitor clicks "Piekrītu". "Noraidīt" is equally
 * prominent; the choice is kept in localStorage and can be changed via "Sīkdatņu iestatījumi".
 * Events never carry personal data (no name, phone, e-mail or exact address).
 */
(function () {
    var GA_ID = "G-XPPV7PMFTT";
    var ADS_ID = "AW-18628174895";              // Google Ads account 963-025-1119
    var ADS_LEAD_LABEL = "HCTFCNe-68kdEK_IzbJF"; // "PACIK.LV pieteikums (vērtējums)" — secondary since 2026-12-11
    // Primary conversion: the visitor answered that they plan to sell (3–6 months or soon).
    var ADS_QUALIFIED_LABEL = "v6bTCPLa_skdEK_IzbJF"; // "PACIK.LV kvalificēts pārdevējs (silts/karsts)"
    var QUALIFIED_VALUE = { warm_lead: 50, hot_lead: 100, lead_warm: 50, lead_hot: 100 };  // EUR, relative weights for bidding
    var KEY = "pacik_consent_v1";
    var loaded = false;

    function choice() {
        try { return JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { return null; }
    }

    function load() {
        if (loaded) return;
        loaded = true;
        window.dataLayer = window.dataLayer || [];
        window.gtag = function () { window.dataLayer.push(arguments); };
        gtag("consent", "default", { analytics_storage: "granted", ad_storage: "granted",
            ad_user_data: "granted", ad_personalization: "granted" });
        gtag("js", new Date());
        gtag("config", GA_ID, { anonymize_ip: true });
        if (ADS_ID) gtag("config", ADS_ID);
        var s = document.createElement("script");
        s.async = true;
        s.src = "https://www.googletagmanager.com/gtag/js?id=" + GA_ID;
        document.head.appendChild(s);
    }

    function clearGoogleCookies() {
        document.cookie.split(";").forEach(function (c) {
            var name = c.split("=")[0].trim();
            if (/^(_ga|_gid|_gcl|_gat)/.test(name)) {
                ["", "; domain=.pacik.lv", "; domain=pacik.lv"].forEach(function (d) {
                    document.cookie = name + "=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/" + d;
                });
            }
        });
    }

    function save(value) {
        try { localStorage.setItem(KEY, JSON.stringify({ value: value, at: new Date().toISOString() })); } catch (e) {}
        hide();
        if (value === "granted") load();
        else if (loaded) {
            gtag("consent", "update", { analytics_storage: "denied", ad_storage: "denied",
                ad_user_data: "denied", ad_personalization: "denied" });
            clearGoogleCookies();
            location.reload();
        }
        else clearGoogleCookies();
    }

    function hide() {
        var b = document.getElementById("pacikConsent");
        if (b) b.remove();
    }

    function show() {
        if (document.getElementById("pacikConsent")) return;
        var css = document.createElement("style");
        css.textContent = "#pacikConsent{position:fixed;left:12px;right:12px;bottom:12px;z-index:9999;max-width:560px;margin:0 auto;" +
            "background:#071b2c;color:#e7eef1;border-radius:14px;padding:16px 18px;box-shadow:0 10px 40px rgba(0,0,0,.35);" +
            "font:14px/1.45 Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}" +
            "#pacikConsent p{margin:0 0 12px}#pacikConsent a{color:#45d7c2}" +
            "#pacikConsent .row{display:flex;gap:10px;flex-wrap:wrap}#pacikConsent button{flex:1 1 140px;border:0;border-radius:10px;" +
            "padding:11px 14px;font-weight:800;font-size:15px;cursor:pointer}#pacikConsent .yes{background:#13ad9d;color:#fff}" +
            "#pacikConsent .no{background:#fff;color:#071b2c}";
        var box = document.createElement("div");
        box.id = "pacikConsent";
        box.setAttribute("role", "dialog");
        box.setAttribute("aria-label", "Sīkdatņu piekrišana");
        box.innerHTML = "<p>Ar tavu atļauju izmantojam Google Analytics un Google Ads sīkdatnes, lai saprastu, cik apmeklētāju " +
            "izmanto vērtēšanu un kuras reklāmas strādā. Bez tām lapa darbojas tāpat. " +
            "<a href=\"/privatums#sikdatnes\">Uzzināt vairāk</a></p>" +
            "<div class=\"row\"><button type=\"button\" class=\"no\">Noraidīt</button>" +
            "<button type=\"button\" class=\"yes\">Piekrītu</button></div>";
        box.querySelector(".yes").onclick = function () { save("granted"); };
        box.querySelector(".no").onclick = function () { save("denied"); };
        document.head.appendChild(css);
        if (typeof window.pacikTranslate === "function") window.pacikTranslate(box);  // /ru and /en
        document.body.appendChild(box);
    }

    // Public helpers used by the page.
    window.pacikTrack = function (name, params) {
        if (!loaded || typeof window.gtag !== "function") return;
        gtag("event", name, params || {});
        if ((name === "lead_submitted" || name === "generate_lead") && ADS_ID && ADS_LEAD_LABEL) {
            gtag("event", "conversion", { send_to: ADS_ID + "/" + ADS_LEAD_LABEL });
        }
        if (QUALIFIED_VALUE[name] && ADS_ID && ADS_QUALIFIED_LABEL) {
            gtag("event", "conversion", { send_to: ADS_ID + "/" + ADS_QUALIFIED_LABEL,
                value: QUALIFIED_VALUE[name], currency: "EUR" });
        }
    };
    window.pacikCookieSettings = function (event) {
        if (event) event.preventDefault();
        show();
    };

    var current = choice();
    if (current && current.value === "granted") load();
    else if (current) clearGoogleCookies();  // also removes anything written just before a revoke reload
    function start() { if (!current) show(); }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
})();
