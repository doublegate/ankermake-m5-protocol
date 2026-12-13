// Entry point of the web UI, loaded with <script type="module">. The modules under core/ and
// tabs/ were split out of the former static/ankersrv.js; each module's init() holds the statements
// that ran inside that file's DOM-ready callback, and they run here on DOM ready, in the order in which
// each module's first statement appeared there.
import { init as initUi } from "./core/ui.js";
import { init as initHomeConsole } from "./tabs/home-console.js";
import { init as initHome } from "./tabs/home.js";
import { init as initSetup } from "./tabs/setup.js";
import { init as initOctoprintApps } from "./tabs/octoprint-apps.js";
import { init as initBedlevel } from "./tabs/bedlevel.js";
import { init as initGcode } from "./tabs/gcode.js";
import { init as initHomeChart } from "./tabs/home-chart.js";
import { init as initHistory } from "./tabs/history.js";
import { init as initTimelapse } from "./tabs/timelapse.js";
import { init as initDebug } from "./tabs/debug.js";
import { init as initFilaments } from "./tabs/filaments.js";
import { init as initPrinter } from "./core/printer.js";

$(function () {
    initUi();
    initHomeConsole();
    initHome();
    initSetup();
    initOctoprintApps();
    initBedlevel();
    initGcode();
    initHomeChart();
    initHistory();
    initTimelapse();
    initDebug();
    initFilaments();
    initPrinter();
});
