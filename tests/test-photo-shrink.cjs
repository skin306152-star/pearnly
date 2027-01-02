// 上传前缩照片（public/desk/photo.js，Desk 与手机盘点页同一份）：
// - 不认 `imageOrientation: "from-image"` 的浏览器（Chrome 111 及更早，Windows 7 / 8 停在 109；线上 12-21）改用 <img> 解码，照样缩；
// - 那时 <img> 也不会转正的更早浏览器、解不开的文件照旧抛错，由调用方上传原图；
// - 没超过上限的原样返回，`always` 时也转 JPEG；
// - 原样返回的那些，名字写成另一种图片的按文件头改扩展名（D-185：框架「拍照」把 JPEG 叫 .png，直传时服务端手上没有字节）。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/photo.js', 'utf8');
const RULE = { max_long_edge: 2400, quality: 0.92 };
function browser({ enumeration = true, orients = true, size = [8000, 6000], broken = false } = {}) {
  const drawn = [], urls = [], window = { CSS: { supports: () => orients } };
  let closed = 0;
  class Image { async decode() { [this.naturalWidth, this.naturalHeight] = size; } }
  vm.runInNewContext(source, { window, TypeError, File, Image,
    URL: { createObjectURL: () => { urls.push('open'); return 'blob:1'; }, revokeObjectURL: () => urls.push('closed') },
    createImageBitmap: async (_file, options) => {
      if (broken) throw new DOMException('The source image could not be decoded.', 'InvalidStateError');
      if (!enumeration && options.imageOrientation === 'from-image') throw new TypeError("The provided value 'from-image' is not a valid enum value");
      return { width: size[0], height: size[1], close: () => { closed += 1; } };
    },
    document: { createElement: () => { const canvas = { getContext: () => ({ drawImage: () => drawn.push([canvas.width, canvas.height]) }),
      toBlob: (done, type) => done(new Blob(['x'], { type })) }; return canvas; } } });
  return { shrink: (rule = RULE) => window.pearnlyShrinkPhoto(new File(['raw'], 'IMG_1.png', { type: 'image/png' }), rule),
    pass: (file) => window.pearnlyShrinkPhoto(file, RULE), drawn, urls, closed: () => closed, true_name: window.pearnlyTrueName };
}
(async () => {
  for (const enumeration of [true, false]) {
    const page = browser({ enumeration });
    const file = await page.shrink();
    assert.deepEqual([file.name, file.type], ['IMG_1.jpg', 'image/jpeg']);
    assert.deepEqual(page.drawn, [[4000, 3000], [2400, 1800]], 'halved first, then to the target');
    assert.deepEqual([page.urls, page.closed()], enumeration ? [[], 1] : [['open', 'closed'], 0]);
  }
  await assert.rejects(browser({ enumeration: false, orients: false }).shrink(), /not a valid enum value/);
  await assert.rejects(browser({ broken: true }).shrink(), /could not be decoded/);
  assert.equal((await browser({ size: [1200, 900] }).shrink()).name, 'IMG_1.png', 'small photos are sent as they are');
  // 直传的名字在这里就得是对的：字节不动、类型跟着改；名字本来对的、不是这四种的是同一个文件
  const heads = { jpg: [0xff, 0xd8, 0xff, 0xe0], png: [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], webp: [0x52, 0x49, 0x46, 0x46, 1, 2, 3, 4, 0x57, 0x45, 0x42, 0x50] };
  const named = browser({ size: [1200, 900] });
  for (const [kind, name, want, type] of [['jpg', 'capture_1.png', 'capture_1.jpg', 'image/jpeg'], ['webp', 'a.b.jpeg', 'a.b.webp', 'image/webp'], ['png', 'c.jpg', 'c.png', 'image/png'],
    ['jpg', 'd.JPEG', 'd.JPEG', null], ['png', 'e.png', 'e.png', null], ['jpg', 'f.heic', 'f.heic', null], ['jpg', 'photo', 'photo', null]]) {
    const given = new File([Uint8Array.from(heads[kind]), 'rest'], name, { type: 'image/png', lastModified: 5 });
    const back = await named.pass(given);
    assert.equal(back.name, want, name);
    if (!type) { assert.equal(back, given, name); continue; }
    assert.deepEqual([back.type, back.size, back.lastModified], [type, given.size, 5]);
    assert.deepEqual(new Uint8Array(await back.arrayBuffer()), new Uint8Array(await given.arrayBuffer()));
  }
  const small = browser({ size: [1200, 900] });
  assert.equal((await small.shrink({ ...RULE, always: true })).type, 'image/jpeg');
  assert.deepEqual(small.drawn, [[1200, 900]]);
  // 调用方走这一份，不再各写一份
  const caller = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js', 'utf8');
  assert.ok(caller.includes('window.pearnlyShrinkPhoto(') && !caller.includes('createImageBitmap('));
  // Desk 上传口：解不开的照片（坏图、桌面浏览器的 HEIC）原样上传、不当页面报错回传；别的错照报，也照样上传（D-178）
  const desk_js = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js', 'utf8');
  const caught = [], desk = {}, thrown = [];
  const scope = { p: desk, Blob, frappe: { boot: { pearnly_shrink_photos: RULE } }, window: { pearnlyShrinkPhoto: async () => { throw thrown.at(-1); } },
    pearnlyCaught: (error, kind) => caught.push([error.name, kind]) };
  vm.runInNewContext(desk_js.slice(desk_js.indexOf('p.shrink_photo = '), desk_js.indexOf('p.success = ')), scope);
  const raw = new File(['raw'], 'broken.jpg', { type: 'image/jpeg' });
  for (const [error, reported] of [[new DOMException('The source image could not be decoded.', 'InvalidStateError'), 0],
    [new DOMException('The source image cannot be decoded.', 'EncodingError'), 0], [new TypeError('x is not a function'), 1]]) {
    thrown.push(error); caught.length = 0;
    assert.equal(await desk.shrink_photo(raw), raw);
    assert.equal(caught.length, reported, error.name);
  }
  // 库存卡、物料图片：小图片、GIF / BMP 也转，规格由调用方给
  let given;
  scope.window.pearnlyShrinkPhoto = async (file, rule) => { given = rule; return 'small'; };
  const gif = new File([Uint8Array.from([0x47])], 'a.gif', { type: 'image/gif' });
  assert.equal(await desk.shrink_photo(gif, { max_long_edge: 1024, quality: 0.8, always: true }), 'small');
  assert.deepEqual([given.max_long_edge, given.quality, given.always], [1024, 0.8, true]);
  // 不缩的图片（名字、类型写成 BMP / TIFF 的）走同一个改名；PDF 不碰
  const real = browser(); scope.window.pearnlyTrueName = real.true_name;
  const bitmap = new File([Uint8Array.from(heads.jpg)], 'scan.tif', { type: 'image/tiff' }), pdf = new File(['%PDF'], 'a.pdf', { type: 'application/pdf' });
  assert.equal((await desk.shrink_photo(bitmap)).name, 'scan.jpg');
  assert.equal(await desk.shrink_photo(pdf), pdf);
  // 缩略图（`p.photo`）：显示不了的（保存时才转的 TIFF）换成文件图标加文件名；登记文件的编号地址不当文件名
  const product = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/product.js', 'utf8');
  const made = [];
  const $ = html => { const node = { html_: html, attrs: {}, children: [] };
    Object.assign(node, { attr(key, value) { node.attrs[key] = value; return node; }, on(name, fn) { node[name] = fn; return node; },
      html(value) { node.icon = value; return node; }, text(value) { node.label = value; return node; },
      append(child) { node.children.push(child); return node; }, replaceAll(target) { node.replaced = target; return node; } });
    made.push(node); return node; };
  const p = {};
  vm.runInNewContext(product.slice(product.indexOf('p.photo = '), product.indexOf('// ── 上传前缩照片')), { p, $, __: text => text, frappe: { utils: { icon: name => `icon:${name}` } } });
  for (const [url, name, label] of [['/private/files/scan.tif', 'scan.tif', 'scan.tif'], ['/private/files/a.tif', undefined, 'a.tif'], ['/private/files/ERO-1.bin', undefined, 'Temporarily unavailable']]) {
    made.length = 0;
    const image = p.photo(url, name);
    assert.equal(image.attrs.src, url);
    assert.equal(made.length, 1, 'a picture that loads stays a picture');
    image.error({ target: 'broken' });
    assert.deepEqual([made[1].replaced, made[1].icon, made[1].children[0].label], ['broken', 'icon:file', label]);
  }
  // 有小图先画小图；小图取不到（过期、存放处还没有这一版）换大图再取一次，大图也取不到才是图标
  made.length = 0;
  const small_first = p.photo('/private/files/ERO-1.bin', '', 'https://store/t/1');
  assert.equal(small_first.attrs.src, 'https://store/t/1');
  const shown = { src: 'https://store/t/1', getAttribute: () => shown.src };
  small_first.error({ target: shown });
  assert.deepEqual([shown.src, made.length], ['/private/files/ERO-1.bin', 1]);
  small_first.error({ target: shown });
  assert.equal(made[1].replaced, shown);
  // 收银台商品图：小图地址过期取不到，换大图再取一次；大图也取不到才交给官方画缩写
  const pos = fs.readFileSync('apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/pos/pearnly-pos-adapter.js', 'utf8');
  const till = {};
  vm.runInNewContext(pos.slice(pos.indexOf('const full_image = '), pos.indexOf('// 「一条我们的商品」')) + ';Object.assign(till, { item_image, retry_full });', { till });
  const tile = { src: till.item_image({ image_url: '/private/files/a.bin', image_thumb: 'https://store/t/a' }), getAttribute: () => tile.src };
  assert.equal(tile.src, 'https://store/t/a');
  assert.deepEqual([till.retry_full(tile), tile.src, till.retry_full(tile)], [true, '/private/files/a.bin', false]);
  assert.equal(till.item_image({ image_url: '/files/b.jpg' }), '/files/b.jpg');
  console.log('photo shrink: ok');
})();
