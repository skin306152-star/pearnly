// Reproduce Desk's constructor-time app_ready event, before frappe.app assignment.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let ready;
const nativeLogout = () => 'native';
const frappe = {
  provide() {}, re_route: {}, pearnly: {}, app: {}, set_route(route){frappe.route = route;},
  // 共享层现在把多级面包屑挂到原生 `frappe.breadcrumbs` 上（商品/入库/出库/收发存/盘点
  // 共用一份），所以这个假环境得给出那个对象。
  breadcrumbs: { set_custom_breadcrumbs() {} },
  // 共享层会替换 `frappe.ui.Sidebar`（产品站点只认自己那份侧栏）—— 真 Desk 里这个
  // 类一定在，假环境里要给出一个，否则 `class ProductSidebar extends NativeSidebar`
  // 直接抛 "Class extends value undefined"（2026-09-23 之前这支测试就是这么红的）。
  ui: {ThemeSwitcher: class {}, get_current_theme:()=>"light", Sidebar: class {}, SidebarHeader: class {
    get_display_siblings(){return [{name:'toggle-theme'},{name:'toggle-full-width'},{name:'toggle-sidebar'}];}
    populate_dropdown_menu(){this.rendered_items = this.dropdown_items.slice();}
  }},
  // `frappe.boot.user` 在真 Desk 里一定有（个人信息页的静音开关会回写它的 `mute_sounds`）。
  boot: {pearnly_product:'dms', user:{mute_sounds:0},
    desk_settings:{search_bar:1,notifications:1,form_navigation_buttons:1}, navbar_settings:{settings_dropdown:[]},
    pearnly_pages:['pearnly-home','pearnly-connect'],
    pearnly_account_actions:[{name:'language',label:'Language',action:'language'}]},
  Application: class { constructor() { ready(); } logout() { return nativeLogout(); } },
};
const opened = [];
// jQuery 桩：`$(x).on(event, handler)` 可以注册**多组**（`product.js` 除了挂 `app_ready`，
// 还挂了多行框自增长的委托事件），所以按事件名收进一张表；`app_ready` 那一条照旧能取到。
const handlers = {};
// Native frappe/provide.js creates this model cache before Desk app scripts load.
// product.js now warms the currency symbol there without a privileged Currency RPC.
const locals = {};
const context = {frappe, locals, window:{open:(url)=>opened.push(url)}, document:{body:{classList:{add(){}}}},
  $: () => ({on(event, handler) { (handlers[event] = handlers[event] || []).push(handler); }}),
  __: text=>text};
vm.runInNewContext(fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js','utf8'),context);
assert.equal(frappe.boot.sysdefaults.currency, 'THB', 'An unset site currency gets the product default');
assert.equal(locals[':Currency'].THB.name, 'THB');
assert.equal(locals[':Currency'].THB.symbol, '฿', 'Native currency cache is warmed before the first Desk paint');
assert.equal((handlers.app_ready || []).length, 1, '构造期仍然挂上 app_ready');
ready = handlers.app_ready[0];
frappe.app = new frappe.Application();
assert.match(frappe.app.logout.toString(), /pearnly_core.identity.sign_out/);
assert.equal(frappe.boot.navbar_settings.settings_dropdown.length,0,'Account language is only in native User profile');
console.log('PASS native constructor-time logout extension and no duplicate account menu');
const header = new frappe.ui.SidebarHeader();
header.dropdown_items = [{name:'desktop'},{name:'website'},{name:'help'},{name:'display'},{name:'logout'}];
header.add_navbar_items();
// Native order asked for by the user, with the product's own sidebar reorder kept:
// home, website, divider, reorder-sidebar, display, reload, divider, logout.
assert.deepEqual(Array.from(header.dropdown_items,item=>item.is_divider?'divider':item.name),
  ['home','website','divider','reorder-sidebar','display','reload','divider','logout']);
assert.deepEqual(Array.from(header.dropdown_items.find(i=>i.name==='display').items,item=>item.name),
  ['toggle-theme','toggle-full-width','toggle-sidebar'],'Display keeps the native theme/full-width/sidebar actions');
const reorderSidebar = header.dropdown_items.find(i=>i.name==='reorder-sidebar');
assert.equal(typeof reorderSidebar.condition, 'function');
assert.equal(reorderSidebar.condition(), true, 'Sidebar reorder stays available while the product has several pages');
header.dropdown_items.find(item=>item.name==='home').onClick();
assert.equal(frappe.route,'/desk/pearnly-home','Home opens this product subscription home, not the control plane');
header.dropdown_items.find(item=>item.name==='website').onClick();
assert.deepEqual(opened,['https://pearnly.com']);
header.populate_dropdown_menu();
assert.deepEqual(Array.from(header.rendered_items,item=>item.name),
  ['home','website','reorder-sidebar','display','reload','logout'],
  'Dividers only render in the native context menu, never as an undefined row');
assert.equal(header.dropdown_items.filter(item=>item.is_divider).length,2,'Dividers stay in the dropdown contract');

assert.equal(frappe.boot.desk_settings.search_bar,0);
assert.equal(frappe.boot.desk_settings.notifications,0);
assert.equal(frappe.boot.desk_settings.form_navigation_buttons,0);
console.log('PASS product hides unsupported search/notifications/navigation; native order home/website/display/reload/logout');

assert.equal(frappe.re_route[""],"/desk/pearnly-home");

// User profile scoping: every visible field keeps the tab/section/column it really lives in.
let profileHandlers = {};
const toggled = {};
const properties = [];
const refreshed = [];
const profileFrappe = {
  // `user.mute_sounds` 是框架 `play_sound` 的判据；个人信息页保存后会当场回写它。
  boot: {pearnly_product:'dms', user:{mute_sounds:0}, pearnly_native_account:true, pearnly_sidebar:'DMS'},
  session: {user:'operator@example.test'},
  set_route() {}, pearnly: {add_refresh() {}},
  app: {sidebar: {sidebar_title:'DMS', setup() {}}},
  ui: {form: {on(doctype, handlers) { assert.equal(doctype,'User'); profileHandlers = handlers; }}},
};
vm.runInNewContext(fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/user.js','utf8'),
  {frappe: profileFrappe, window: {location: {assign() {}}}, __: text => text});
const profileForm = {
  doc: {name:'operator@example.test', mute_sounds:1,
    __onload:{pearnly_account:{company:'Acme Motors', domain:'https://testdms.pearnly.com'}}},
  meta: {fields: [
    {fieldtype:'Section Break', fieldname:'section_break_3'},
    {fieldtype:'Data', fieldname:'email'},
    {fieldtype:'Data', fieldname:'first_name'},
    {fieldtype:'Data', fieldname:'pearnly_company'},
    {fieldtype:'Data', fieldname:'pearnly_domain'},
    {fieldtype:'Data', fieldname:'middle_name'},
    {fieldtype:'Data', fieldname:'last_name'},
    {fieldtype:'Column Break', fieldname:'column_break_11'},
    {fieldtype:'Data', fieldname:'username'},
    {fieldtype:'Link', fieldname:'language'},
    {fieldtype:'Autocomplete', fieldname:'time_zone'},
    {fieldtype:'Check', fieldname:'mute_sounds'},
    {fieldtype:'Button', fieldname:'pearnly_change_password'},
    {fieldtype:'Section Break', fieldname:'sb1'},
    {fieldtype:'Table', fieldname:'roles'},
    {fieldtype:'Tab Break', fieldname:'settings_tab'},
    {fieldtype:'Select', fieldname:'desk_theme'},
  ]},
  toggle_display(fieldname, show) { toggled[fieldname] = show; },
  set_df_property(fieldname, property, value) { properties.push([fieldname, property, value]); },
  refresh_field() {}, refresh_fields() { refreshed.push('refresh_fields'); },
  remove_custom_button() {},
  $wrapper: {addClass() {}, find: () => ({remove() {}})},
  page: {clear_menu() {}, sidebar: {hide() {}}, clear_icons() {}},
  dashboard: {hide() {}},
};
profileHandlers.refresh(profileForm);
assert.equal(profileForm.doc.pearnly_company,'Acme Motors');
assert.equal(profileFrappe.boot.user.mute_sounds, 1,
  'saving the mute switch takes effect right away, without a full page load');
assert.deepEqual(properties, [['email','read_only',1]]);
// 姓名（用户 10-30）：名、姓可改，用户名只读显示；middle_name 照旧不露。
for (const name of ['section_break_3','column_break_11','email','username','first_name','last_name','language','time_zone','pearnly_change_password']) {
  assert.equal(toggled[name], true, `${name} must stay visible`);
}
for (const name of ['middle_name','roles','sb1','settings_tab','desk_theme']) {
  assert.equal(toggled[name], false, `${name} must stay hidden`);
}
assert.deepEqual(refreshed, ['refresh_fields'], 'Layout is refreshed so first paint matches a later form refresh');
console.log('PASS profile keeps visible fields with their real tab/section/column ancestors');

// 没开某个页面的人直接打开：交给框架原生的无权限页（`frappe.show_not_permitted`），不建空白页面壳；
// 开了的照常建页面、渲染（ERP 任务管理复测 10-23：原来只在标题旁写「无权限」、页面一片空白）。
{
  const shown = [], built = [], rendered = [];
  frappe.show_not_permitted = name => shown.push(name);
  frappe.ui.make_app_page = options => { built.push(options.title); return {set_title_sub() {}}; };
  frappe.pearnly.texts = async () => (key => key);
  frappe.pages = {'pearnly-tasks': {}, 'pearnly-home': {}};
  frappe.pearnly.register('pearnly-tasks', 'work.', 'Tasks', async () => rendered.push('pearnly-tasks'));
  frappe.pearnly.register('pearnly-home', 'home.', 'Home', async () => rendered.push('pearnly-home'));
  (async () => {
    await frappe.pages['pearnly-tasks'].on_page_load({});
    assert.deepEqual(shown, ['pearnly-tasks'], 'A page outside the user\'s pages shows the native not-permitted page');
    assert.deepEqual(built, [], 'No empty app page is built for a page the user may not open');
    assert.deepEqual(rendered, []);
    await frappe.pages['pearnly-home'].on_page_load({});
    assert.deepEqual(shown, ['pearnly-tasks']);
    assert.deepEqual(built, ['Home']);
    assert.deepEqual(rendered, ['pearnly-home'], 'A permitted page still renders');
    console.log('PASS a page the user may not open shows the native not-permitted page');
  })().catch(error => { console.error(error); process.exit(1); });
}

// A Dialog receives a new set of value/label pairs after each product lookup.
// Native Autocomplete refreshes data at creation, unlike native Select's refresh.
class NativeAutocomplete {
  set_options() { this._data = this.df.options; if (this.awesomplete) this.awesomplete._list = this._data; }
  set_formatted_input(value) { this.display = this._data?.find(row => row.value === value)?.label || value; }
  // Frappe 16.33.0 ControlAutocomplete.validate reads the awesomplete list directly (it throws when there is none).
  validate(value) { const list = this.awesomplete._list.map(row => row.value); return !list.length || list.includes(value) ? value : ''; }
}
const selectFrappe = {boot:{pearnly_product:'erp'},ui:{form:{ControlAutocomplete:NativeAutocomplete}}};
// select.js 末段（弹窗下拉向上展开，12-20）在载入时给 document / window 挂监听：这里只验选择框，给空的监听口
const noListen = {addEventListener() {}};
vm.runInNewContext(fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/select.js','utf8'), {frappe:selectFrappe, document:noListen, window:noListen});
const choice = new selectFrappe.ui.form.ControlSelect();
choice.df = {options:[{value:'row-a',label:'仓库 / A架'}]};
choice.awesomplete = {};
choice.set_formatted_input('row-a');
assert.equal(choice.display,'仓库 / A架');
choice.df.options = [{value:'row-b',label:'仓库 / B架'}];
choice.set_formatted_input('row-b');
assert.equal(choice.display,'仓库 / B架');
assert.equal(choice.validate('row-b'),'row-b');
assert.equal(choice.validate('row-a'),'');
console.log('PASS dynamic native Select refreshes labels and rejects the previous product choice');
// 2026-10-26：只读的原生 Autocomplete 不建输入框，没有选项列表；给它赋值（已提交单据的库位格）不能报错打断整页
const readonlyAuto = new selectFrappe.ui.form.ControlAutocomplete();
readonlyAuto.df = {fieldtype: 'Autocomplete', read_only: 1};
assert.equal(readonlyAuto.validate('A-01'), 'A-01', 'A read-only Autocomplete keeps its value');
const readonlySelect = new selectFrappe.ui.form.ControlSelect();
readonlySelect.df = {options: [{value: 'x', label: 'x'}], read_only: 1};
assert.equal(readonlySelect.validate('x'), 'x', 'A read-only product Select keeps its value');
const liveAuto = new selectFrappe.ui.form.ControlAutocomplete();
liveAuto.df = {options: [{value: 'A-01', label: 'A-01'}]};
liveAuto.awesomplete = {};
liveAuto.set_options();
assert.equal(liveAuto.validate('Z-99'), '', 'An editable Autocomplete still checks its list');
console.log('PASS a read-only Autocomplete keeps its value instead of throwing');
// 2026-10-25：原生 Select 列出全部选项，换成 Autocomplete 后默认只列 99 个；弹层长度跟选项数走，显式 max_items 优先
choice.df.options = Array.from({length: 150}, (_, n) => ({value: `v${n}`, label: `L${n}`}));
choice.set_formatted_input('v0');
assert.equal(choice.awesomplete.maxItems, 150);
choice.df.options = [{value: 'a', label: 'a'}, {value: 'b', label: 'b'}];
choice.set_formatted_input('a');
assert.equal(choice.awesomplete.maxItems, 99);
choice.df.max_items = 1000;
choice.df.options = [{value: 'a', label: 'a'}];
choice.set_formatted_input('a');
assert.equal(choice.awesomplete.maxItems, 1000);
console.log('PASS a product Select lists every option like the native Select');
