// 上传前在浏览器里缩照片（多产品共用：ERP / Cowork 的 Desk 上传口经 `p.shrink_photo`，手机盘点页直接调）。
// 按 EXIF 转正，只缩不放大：长边大于 `max_long_edge` 才缩到它（高质量缩放），存成 JPEG；没超过的原样返回，`always` 为真时也转成
// JPEG。解不开的（PDF、浏览器不认的 HEIC）抛错，由调用方决定照原样上传。
// 没缩的那些按文件头核对扩展名（`true_name`）：框架上传器手机「拍照」把 JPEG 起名 .png，直传存放处时服务端手上没有字节，
// 登记的就是这里交出去的名字（D-185；经服务器的由 `desk/heic.py` 的 `true_name` 改，两处口径一致）。
(() => {
	// `imageOrientation: "from-image"` 是 Chrome 112、Firefox 111、Safari 16 才认的取值，更早的直接抛 TypeError（线上 12-21；
	// Windows 7 / 8 的 Chrome 停在 109）。那时改用 `<img>` 解码：Chrome 81、Safari 13.1 起画到画布上同样按 EXIF 转正；
	// 再早的不会转正，照样抛出去、上传原图（服务端会转）。
	const by_image = async (file) => {
		const url = URL.createObjectURL(file);
		try {
			const image = new Image();
			image.src = url;
			await image.decode();
			return { source: image, width: image.naturalWidth, height: image.naturalHeight };
		} finally {
			URL.revokeObjectURL(url);
		}
	};
	const decode = async (file) => {
		try {
			const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
			return { source: bitmap, width: bitmap.width, height: bitmap.height, close: () => bitmap.close() };
		} catch (error) {
			if (!(error instanceof TypeError) || !window.CSS?.supports?.("image-orientation", "from-image")) throw error;
			return by_image(file);
		}
	};
	const draw = (source, width, height) => {
		const canvas = document.createElement("canvas");
		canvas.width = width; canvas.height = height;
		const context = canvas.getContext("2d");
		context.imageSmoothingEnabled = true;
		context.imageSmoothingQuality = "high";
		context.drawImage(source, 0, 0, width, height);
		return canvas;
	};
	const HEADS = [["jpg", "image/jpeg", /^ffd8ff/, /^jpe?g$/i], ["png", "image/png", /^89504e470d0a1a0a/, /^png$/i],
		["gif", "image/gif", /^47494638(37|39)61/, /^gif$/i], ["webp", "image/webp", /^52494646.{8}57454250/, /^webp$/i]];
	const true_name = async (file) => {
		const [, stem, suffix] = /^(.+)\.(jpe?g|png|gif|webp|bmp|avif|tiff?)$/i.exec(file.name || "") || [];
		if (!stem) return file;
		const head = [...new Uint8Array(await file.slice(0, 12).arrayBuffer())].map((byte) => byte.toString(16).padStart(2, "0")).join("");
		const [proper, type, , accepted] = HEADS.find(([, , starts]) => starts.test(head)) || [];
		if (!proper || accepted.test(suffix)) return file;
		return new File([file], `${stem}.${proper}`, { type, lastModified: file.lastModified || Date.now() });
	};
	window.pearnlyTrueName = true_name;
	window.pearnlyShrinkPhoto = async (file, { max_long_edge, quality, always = false }) => {
		const photo = await decode(file);
		try {
			const scale = Math.min(1, max_long_edge / Math.max(photo.width, photo.height));
			if (scale === 1 && !always) return await true_name(file);
			const width = Math.round(photo.width * scale), height = Math.round(photo.height * scale);
			// 大于目标两倍时先逐次减半，最后一步再缩到目标：一步从 8000 缩到 2400 各浏览器的插值质量不一，容易出锯齿、
			// 糊掉细字（压测窗口 2026-10-01 提醒）。
			let { source, width: w, height: h } = photo;
			while (w / 2 >= width && h / 2 >= height) {
				w = Math.round(w / 2); h = Math.round(h / 2);
				source = draw(source, w, h);
			}
			const canvas = draw(source, width, height);
			const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
			if (!blob) return await true_name(file);
			const name = String(file.name || "photo").replace(/\.[^.]+$/, "") + ".jpg";
			return new File([blob], name, { type: "image/jpeg", lastModified: file.lastModified || Date.now() });
		} finally {
			photo.close?.();
		}
	};
})();
