import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

import { createSettingsCatalogState } from "../src/features/settings/catalog.js";
import { createSettingsEntryController } from "../src/features/settings/entry_controller.js";

const root = new URL("../", import.meta.url);
const settings = readFileSync(new URL("js/pages/setting.js", root), "utf8");
const navigation = readFileSync(new URL("js/shared/ui/navigation.js", root), "utf8");

function functionSource(source, name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.notEqual(start, -1);
  return source.slice(start, source.indexOf("\n}", start) + 2);
}

function fixture({ holdFirstSnapshot, alwaysVisible = [] } = {}) {
  let selectedCar = "EV";
  let loads = 0;
  const events = new Map();
  const context = vm.createContext({
    window: { addEventListener: (name, callback) => events.set(name, callback) },
    SETTINGS: { items: [] },
    UNIT_CYCLE: [],
    settingCatalogState: createSettingsCatalogState(),
    settingRenderToken: 0,
    settingValueRepository: { clear() {}, applyValues() {} },
    rebuildSettingSearchEntries() {},
    document: { getElementById: () => null },
    scheduleSettingInitialLoadingState() {},
    clearSettingInitialLoadingState() {},
    presentSettingsEntry: async catalog => catalog,
  });
  vm.runInContext(functionSource(settings, "commitSettingsCatalog"), context);
  context.settingEntryController = createSettingsEntryController({
    getPreparedCatalog: () => context.SETTINGS,
    snapshotStore: {
      load: async () => {
        loads += 1;
        const items = selectedCar === "Hybrid" ? [...alwaysVisible, "CruiseEcoControl"] : [...alwaysVisible];
        if (loads === 1) await holdFirstSnapshot;
        return { settings: { items } };
      },
    },
    commitCatalog: context.commitSettingsCatalog,
  });
  vm.runInContext(settings.slice(settings.indexOf("let settingsEntryViewPromise"), settings.indexOf("let settingInitialLoadingTimer")), context);
  vm.runInContext(functionSource(settings, "loadSettings"), context);
  vm.runInContext(functionSource(navigation, "runPageEnter"), context);
  return {
    context,
    events,
    get loads() { return loads; },
    selectCar: car => { selectedCar = car; },
    async enterSettings(previous = "tools") {
      vm.runInContext(`runPageEnter("setting", "${previous}", true)`, context);
      await vm.runInContext("settingsEntryViewPromise", context);
    },
  };
}

test("Settings re-entry refreshes a prepared catalog after another client changes the selected car", async () => {
  const app = fixture();
  await app.enterSettings();
  assert.deepEqual(app.context.SETTINGS.items, []);
  app.selectCar("Hybrid");
  await app.enterSettings("logs");
  assert.deepEqual(app.context.SETTINGS.items, ["CruiseEcoControl"]);
  assert.equal(app.loads, 2);
  app.selectCar("EV");
  await app.enterSettings();
  assert.deepEqual(app.context.SETTINGS.items, []);
  assert.equal(app.loads, 3);
});

test("a same-tab selected-car event refreshes the prepared catalog on its next load", async () => {
  const app = fixture();
  await app.enterSettings();
  app.selectCar("Hybrid");
  app.events.get("carrot:paramchange")({ detail: { name: "CarSelected3", value: "Hybrid" } });
  await vm.runInContext("loadSettings()", app.context);
  assert.deepEqual(app.context.SETTINGS.items, ["CruiseEcoControl"]);
  assert.equal(app.loads, 2);
});

test("Settings re-entry queues a fresh snapshot when the old vehicle request is still running", async () => {
  let finishFirstSnapshot;
  const holdFirstSnapshot = new Promise(resolve => { finishFirstSnapshot = resolve; });
  const app = fixture({ holdFirstSnapshot });
  const firstEntry = app.enterSettings();
  app.selectCar("Hybrid");
  const reentry = app.enterSettings("logs");
  finishFirstSnapshot();
  await Promise.all([firstEntry, reentry]);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(app.context.SETTINGS.items, ["CruiseEcoControl"]);
  assert.equal(app.loads, 2);
});

test("split Settings rebuilds the active group after Logs when the selected vehicle is now an EV", async () => {
  const app = fixture({ alwaysVisible: ["CruiseCoastingPercent"] });
  const { context } = app;
  const groupId = "cruise";
  const itemsBox = {
    dataset: {},
    children: [],
    get childElementCount() { return this.children.length; },
  };
  Object.assign(context, {
    CURRENT_PAGE: "setting",
    CURRENT_GROUP: groupId,
    CURRENT_SETTING_DETAIL: null,
    SETTING_INLINE_SEARCH_GROUP: "search",
    DEBUG_UI: false,
    document: { getElementById: id => id === "items" ? itemsBox : null },
    getSettingViewportLayoutSignature: () => "split",
    getSettingDerivedModel: () => ({ getGroupMeta: group => group === groupId }),
    isCompactLandscapeMode: () => true,
    getSettingItemRenderContainer: () => null,
    syncSettingSearchFabState() {},
    renderGroups() {},
    showSettingScreen() {},
    syncSettingGroupChrome() {},
    settingSearchPanelView: { isOpen: () => false },
    renderItems: async group => {
      assert.equal(group, groupId);
      itemsBox.children = context.SETTINGS.items.map(name => ({ dataset: { settingName: name } }));
      itemsBox.dataset.renderedGroup = group;
    },
  });
  for (const name of ["presentSettingsEntry", "syncSettingViewportLayout", "hasRenderedSettingItems"]) {
    vm.runInContext(functionSource(settings, name), context);
  }
  const rows = () => itemsBox.children.map(row => row.dataset.settingName);
  app.selectCar("Hybrid");
  await app.enterSettings();
  assert.equal(itemsBox.dataset.renderedGroup, groupId);
  assert.deepEqual(rows(), ["CruiseCoastingPercent", "CruiseEcoControl"]);

  context.CURRENT_PAGE = "logs";
  vm.runInContext('runPageEnter("logs", "setting", true)', context);
  app.selectCar("EV");
  context.CURRENT_PAGE = "setting";
  await app.enterSettings("logs");
  assert.equal(context.CURRENT_GROUP, groupId);
  assert.deepEqual(rows(), ["CruiseCoastingPercent"]);
});

test("single-column Settings drops cached hybrid results when the same query is reopened on an EV", async () => {
  const app = fixture({ alwaysVisible: ["CruiseCoastingPercent"] });
  const { context } = app;
  const query = "크루즈";
  const searchBox = {
    dataset: {},
    rows: [],
    get childElementCount() { return this.rows.length; },
    classList: { add() {}, remove() {} },
  };
  const elements = {
    settingInlineSearchResults: searchBox,
    carrotTabContent: { classList: { contains: () => true, add() {} } },
  };
  Object.assign(context, {
    CURRENT_PAGE: "setting",
    CURRENT_GROUP: "search",
    CURRENT_SETTING_DETAIL: null,
    SETTING_INLINE_SEARCH_GROUP: "search",
    settingInlineSearchQuery: query,
    DEBUG_UI: false,
    document: { getElementById: id => elements[id] || null },
    getSettingViewportLayoutSignature: () => "single-column",
    isCompactLandscapeMode: () => false,
    isSettingItemsScreenActive: () => false,
    syncSettingSearchFabState() {},
    renderGroups() {},
    mountSettingInlineSearch() {},
    scheduleSettingLiveRefresh() {},
    settingSearchPanelView: { isOpen: () => false },
    renderItems: async (group, { container }) => {
      assert.equal(group, "search");
      assert.equal(container, searchBox);
      searchBox.rows = [...context.SETTINGS.items];
      searchBox.dataset.renderedGroup = group;
      searchBox.dataset.renderedSearchQuery = context.settingInlineSearchQuery;
    },
  });
  for (const name of ["presentSettingsEntry", "syncSettingViewportLayout", "getSettingInlineSearchResultsBox",
    "showSettingInlineSearchResultsInGroups", "hasRenderedInlineSearchResults"]) {
    vm.runInContext(functionSource(settings, name), context);
  }

  app.selectCar("Hybrid");
  await app.enterSettings();
  assert.deepEqual(searchBox.rows, ["CruiseCoastingPercent", "CruiseEcoControl"]);
  assert.equal(searchBox.dataset.renderedSearchQuery, query);

  context.CURRENT_PAGE = "logs";
  vm.runInContext('runPageEnter("logs", "setting", true)', context);
  app.selectCar("EV");
  context.CURRENT_PAGE = "setting";
  await app.enterSettings("logs");

  assert.equal(searchBox.dataset.renderedSearchQuery, query);
  assert.deepEqual(searchBox.rows, ["CruiseCoastingPercent"]);
});

test("catalog replacement discards a render waiting for old group values before another render starts", async () => {
  const app = fixture();
  const { context } = app;
  app.selectCar("Hybrid");
  await app.enterSettings();

  let finishGroupValues;
  const groupValues = new Promise(resolve => { finishGroupValues = resolve; });
  const visibleRows = ["CruiseCoastingPercent"];
  const itemsBox = {
    dataset: { renderedGroup: "cruise" },
    set innerHTML(_value) { visibleRows.length = 0; },
  };
  const requestedRows = [];
  Object.assign(context, {
    CURRENT_GROUP: "cruise",
    SETTING_INLINE_SEARCH_GROUP: "search",
    SETTING_VALUES_TTL_MS: 1000,
    document: { getElementById: id => id === "items" ? itemsBox : null },
    screenItems: null,
    settingTitle: {},
    UI_STRINGS: { en: { setting: "Settings" } },
    LANG: "en",
    getSettingItemEntriesForGroup: () => context.SETTINGS.items.map(name => ({ item: { name } })),
    getSettingProfileByGroup: () => null,
    getSettingGroupLabel: () => "Cruise",
    isCarrotSettingTabActive: () => true,
    isSettingFavoritesGroup: () => false,
    destroySettingProfileActionMenus() {},
    setSettingItemsTitle() {},
    fetchSettingGroupValues: () => {
      requestedRows.push(...context.SETTINGS.items);
      return groupValues;
    },
    settingNodeLabel() {},
    settingViewRuntime: {
      createItemLayoutPlan: ({ entries }) => {
        visibleRows.push(...entries.map(({ item }) => item.name));
        return { rows: [] };
      },
    },
    scheduleSettingOverflowSync() {},
    syncSettingLiveRefresh() {},
    pendingSettingFocus: null,
    requestAnimationFrame() {},
  });
  vm.runInContext(functionSource(settings, "renderItems"), context);

  const oldRender = context.renderItems("cruise");
  assert.deepEqual(requestedRows, ["CruiseEcoControl"]);
  context.commitSettingsCatalog({ items: ["CruiseCoastingPercent"] });
  finishGroupValues({ CruiseEcoControl: 1 });
  await oldRender;

  assert.deepEqual(visibleRows, ["CruiseCoastingPercent"]);
  assert.equal(itemsBox.dataset.renderedGroup, undefined);
});
