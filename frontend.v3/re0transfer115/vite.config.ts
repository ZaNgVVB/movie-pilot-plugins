import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import federation from '@originjs/vite-plugin-federation'
import type { Plugin as PostCssPlugin } from 'postcss'

const GLOBAL_FORBIDDEN_SELECTOR =
  /^(?:html\b|body\b|:root\b|\*\s*(?:$|[,>+~.#[:])|\.v-|\.mdi-|\.rounded(?:\b|-)|\.elevation-\d+\b)/

const vuetifyCssFilter: PostCssPlugin = {
  postcssPlugin: 'vuetify-filter',
  Root(root) {
    const sourcePath = (root.source?.input?.file || '').replaceAll('\\', '/')
    if (
      sourcePath.includes('/node_modules/vuetify/') ||
      sourcePath.includes('/node_modules/@mdi/')
    ) {
      root.nodes = []
      return
    }
    root.walkRules(rule => {
      if (!rule.selector) return
      const selectors = rule.selector
        .split(',')
        .map(s => s.replace(/\s+/g, ' ').trim())
        .filter(Boolean)
      const safe = selectors.filter(sel => !GLOBAL_FORBIDDEN_SELECTOR.test(sel))
      if (safe.length === 0) {
        rule.remove()
      } else if (safe.length !== selectors.length) {
        rule.selector = safe.join(', ')
      }
    })
  },
}

export default defineConfig({
  plugins: [
    vue(),
    federation({
      name: 'Re0Transfer115',
      filename: 'remoteEntry.js',
      exposes: {
        './Page': './src/components/Page.vue',
        './Config': './src/components/Config.vue',
        './AppPage': './src/components/AppPage.vue',
      },
      shared: {
        vue: {
          requiredVersion: false,
          generate: false,
          singleton: true,
        },
        vuetify: {
          requiredVersion: false,
          generate: false,
          singleton: true,
        },
        'vuetify/styles': {
          requiredVersion: false,
          generate: false,
          singleton: true,
        },
      },
      format: 'esm',
    }),
  ],
  build: {
    outDir: '../../plugins.v3/re0transfer115/dist',
    emptyOutDir: true,
    target: 'esnext',
    minify: 'terser',
    cssCodeSplit: true,
    chunkSizeWarningLimit: 1000,
  },
  css: {
    postcss: {
      plugins: [
        {
          postcssPlugin: 'internal:charset-removal',
          AtRule: {
            charset(atRule) {
              if (atRule.name === 'charset') {
                atRule.remove()
              }
            },
          },
        },
        vuetifyCssFilter,
      ],
    },
  },
  server: {
    port: 5015,
    cors: true,
    origin: 'http://localhost:5015',
  },
})
