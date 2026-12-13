// Run "npm run icon" in desktop after replacing the source PNG.
// Keep the ICO in version control so backend-only builds never need Electron.
const { app, nativeImage } = require('electron');
const fs = require('node:fs');
const path = require('node:path');

function writeIcon() {
  const master = nativeImage.createFromPath(path.join(__dirname, 'chat-archive.png'));
  const { width, height } = master.getSize();
  if (width !== height || width < 256) throw new Error('Expected square artwork at least 256 px wide');

  // Exact PNG frames for the tray, taskbar and Explorer at common Windows scales.
  const sizes = [16, 20, 24, 28, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128, 256];
  const directory = Buffer.alloc(6 + 16 * sizes.length);
  directory.writeUInt16LE(1, 2); // ICONDIR, type icon
  directory.writeUInt16LE(sizes.length, 4);
  let offset = directory.length;
  const frames = sizes.map((size, index) => {
    const png = master.resize({ width: size, height: size, quality: 'best' }).toPNG();
    const entry = 6 + 16 * index;
    directory[entry] = directory[entry + 1] = size === 256 ? 0 : size;
    directory.writeUInt16LE(1, entry + 4);
    directory.writeUInt16LE(32, entry + 6);
    directory.writeUInt32LE(png.length, entry + 8);
    directory.writeUInt32LE(offset, entry + 12);
    offset += png.length;
    return png;
  });
  fs.writeFileSync(path.join(__dirname, '../assets/icon.ico'), Buffer.concat([directory, ...frames]));
}

app.whenReady().then(() => {
  writeIcon();
  app.quit();
}).catch(error => {
  console.error(error);
  app.exit(1);
});
