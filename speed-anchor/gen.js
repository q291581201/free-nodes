// 生成 Vercel 静态目录下的固定大小测速文件：public/speed.bin
// 大小用 SPEED_FILE_BYTES 覆盖，默认 10 MiB。内容是不可压缩的伪随机字节，
// 避免 CDN 压缩导致测出来的吞吐虚高。
const fs = require("fs");
const path = require("path");

const CHUNK = 1 << 20; // 1 MiB
const SIZE = Number(process.env.SPEED_FILE_BYTES || 10 * 1024 * 1024);
const out = path.join(__dirname, "public", "speed.bin");

if (!Number.isFinite(SIZE) || SIZE < CHUNK || SIZE % CHUNK !== 0) {
  throw new Error("SPEED_FILE_BYTES 必须是 1 MiB 的整数倍且不小于 1 MiB");
}

// xorshift32：足够快，且产物不可压缩，不引入额外依赖
let seed = 0x9e3779b9;
const chunk = Buffer.allocUnsafe(CHUNK);
for (let i = 0; i < CHUNK; i++) {
  seed ^= seed << 13;
  seed >>>= 0;
  seed ^= seed >>> 17;
  seed ^= seed << 5;
  seed >>>= 0;
  chunk[i] = seed & 0xff;
}

fs.mkdirSync(path.dirname(out), { recursive: true });
const fd = fs.openSync(out, "w");
for (let written = 0; written < SIZE; written += CHUNK) {
  fs.writeSync(fd, chunk);
}
fs.closeSync(fd);
console.log(`已生成 ${out}（${(SIZE / 1024 / 1024).toFixed(0)} MiB）`);
