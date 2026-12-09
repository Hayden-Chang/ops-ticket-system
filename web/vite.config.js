import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const proxy = {
    '/api/ops': {
      target: env.VITE_OPS_API_TARGET || env.VITE_API_TARGET || 'http://127.0.0.1:8112',
      changeOrigin: false,
    },
  };
  return { server: { proxy }, preview: { proxy } };
});
