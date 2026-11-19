import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import path from 'node:path';
const [root,cacheDir]=process.argv.slice(2);
const lookup=createRequire(path.join(root,'package.json'));
const {createServer}=await import(pathToFileURL(lookup.resolve('vite')).href);
process.env.FINAGENT_ADMIN_BACKEND_URL='http://127.0.0.1:8001';
const server=await createServer({root,configLoader:'runner',configFile:path.join(root,'vite.config.ts'),cacheDir,server:{host:'127.0.0.1',port:5174,strictPort:true}});
await server.listen();server.printUrls();
