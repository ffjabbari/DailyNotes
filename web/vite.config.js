import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Served at https://ffjconsultingllc.com/docs2/dailynotes/ behind the website's sign-in; the API is /docs2/dailynotes/api/.
export default defineConfig({ base: '/docs2/dailynotes/', plugins: [react()], build: { outDir: 'dist', emptyOutDir: true } })
