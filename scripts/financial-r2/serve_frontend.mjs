import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import path from 'node:path';

const [root, cacheDir, frontendPort = '5173', backendPort = '8000'] = process.argv.slice(2);
const lookup = createRequire(path.join(root, 'package.json'));
const {createServer} = await import(pathToFileURL(lookup.resolve('vite')).href);
process.env.FINAGENT_BACKEND_URL = `http://127.0.0.1:${backendPort}`;
const server = await createServer({
  root,
  configLoader: 'runner',
  configFile: path.join(root, 'vite.config.ts'),
  cacheDir,
  // The main project uses plain CSS; do not inherit another project's PostCSS.
  css: {postcss: {plugins: []}},
  server: {host: '127.0.0.1', port: Number(frontendPort), strictPort: true},
});
await server.listen();
server.printUrls();
