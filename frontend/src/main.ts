import { createApp } from 'vue';
import ElementPlus from 'element-plus';
import zhCn from 'element-plus/es/locale/lang/zh-cn';
import { createPinia } from 'pinia';
import 'element-plus/dist/index.css';
import 'element-plus/theme-chalk/dark/css-vars.css';
import App from './App.vue';
import './style.css';
import './details.css';
import './module-card-theme.css';

createApp(App).use(createPinia()).use(ElementPlus, { locale: zhCn }).mount('#app');
