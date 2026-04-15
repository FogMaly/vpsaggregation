import { createApp } from 'vue'
import { createPinia } from 'pinia'
import router from './router'
import App from './App.vue'
import './main.css'
import './utils/backgroundManager' // 导入背景管理器

const app = createApp(App)
app.use(createPinia())
app.use(router)
app.mount('#app')
