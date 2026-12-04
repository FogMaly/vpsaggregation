import { createApp } from 'vue'
import { createPinia } from 'pinia'
import router from './router'
import App from './App.vue'
import UiIcon from './components/UiIcon.vue'
import { installFrontendReleaseRecovery } from './utils/releaseRecovery'
import './main.css'

installFrontendReleaseRecovery(router)
const app = createApp(App)
app.use(createPinia())
app.use(router)
app.component('UiIcon', UiIcon)
app.mount('#app')
