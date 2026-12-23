import { createApp } from 'vue'
import AppPage from './components/AppPage.vue'

// 仅用于本地独立 dev 调试；不会进入联邦 remoteEntry 产物
const app = createApp(AppPage, {
  pluginId: 'Re0Transfer115',
  navKey: 'main',
})
app.mount('#app')
