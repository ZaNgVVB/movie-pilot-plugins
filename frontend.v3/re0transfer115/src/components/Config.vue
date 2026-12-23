<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import type { HostApiClient, HostToast, PluginConfigForm } from '../types/plugin'

const DEFAULT_CONFIG: PluginConfigForm = {
  enabled: false,
  notify: true,
  sidebar_nav_enabled: true,
  re0_base_url: 'https://re0.me',
  re0_cookie: '',
  re0_enable_browser_unlock: true,
  re0_request_timeout: 25,
  reuse_p115disk: true,
  reuse_p115strmhelper: true,
  p115disk_plugin_id: 'P115Disk',
  p115strmhelper_plugin_id: 'P115StrmHelper',
  u115_cookie: '',
  p115_request_interval: 2.5,
  default_target_dir: '/我的接收/Re0转存',
  movie_target_dir: '/我的接收/Re0转存/电影',
  tv_target_dir: '/我的接收/Re0转存/剧集',
  anime_target_dir: '/我的接收/Re0转存/动漫',
  custom_target_dirs: [],
  auto_organize: false,
  auto_subscribe_enabled: false,
  auto_subscribe_cron: '0 */2 * * *',
  auto_subscribe_on_added: false,
  auto_max_points: 0,
  auto_batch_limit: 10,
  include_keywords: '',
  exclude_keywords: 'TC,TS,枪版,预告,花絮',
  quality_priority: '2160p,4K,Remux,原盘,杜比视界,HDR,1080p',
  onlyonce: false,
}

const props = withDefaults(
  defineProps<{
    initialConfig?: Partial<PluginConfigForm>
    api?: HostApiClient
    pluginId?: string
    sourcePluginId?: string
  }>(),
  {
    initialConfig: () => ({}),
    pluginId: 'Re0Transfer115',
    sourcePluginId: '',
  },
)

const emit = defineEmits<{
  (e: 'save', config: PluginConfigForm): void
  (e: 'close'): void
  (e: 'switch'): void
}>()

const toast = inject<HostToast | null>('moviepilot:toast', null)
const showRe0Cookie = ref(false)
const show115Cookie = ref(false)

const form = ref<PluginConfigForm>({
  ...DEFAULT_CONFIG,
  ...(props.initialConfig || {}),
})

watch(
  () => props.initialConfig,
  next => {
    form.value = {
      ...DEFAULT_CONFIG,
      ...(next || {}),
    }
  },
  { deep: true },
)

const customDirsText = computed({
  get: () => (Array.isArray(form.value.custom_target_dirs) ? form.value.custom_target_dirs.join('\n') : ''),
  set: (val: string) => {
    form.value.custom_target_dirs = val
      .split(/\r?\n/)
      .map(s => s.trim())
      .filter(Boolean)
  },
})

function handleSave() {
  const payload: PluginConfigForm = {
    ...form.value,
    re0_request_timeout: Number(form.value.re0_request_timeout) || 25,
    p115_request_interval: Math.max(0.5, Number(form.value.p115_request_interval) || 2.5),
    auto_max_points: Math.max(0, Number(form.value.auto_max_points) || 0),
    auto_batch_limit: Math.max(1, Number(form.value.auto_batch_limit) || 10),
  }
  emit('save', payload)
  toast?.success('配置已提交保存')
}
</script>

<template>
  <div class="re0-config-root">
    <!-- 基础开关 -->
    <v-card variant="outlined">
      <v-card-title class="re0-card-heading">基础开关</v-card-title>
      <v-card-text>
        <div class="re0-switch-grid">
          <v-switch v-model="form.enabled" label="启用插件" color="primary" hide-details />
          <v-switch v-model="form.notify" label="开启 MP 消息通知" color="primary" hide-details />
          <v-switch
            v-model="form.sidebar_nav_enabled"
            label="在左侧导航栏显示独立入口"
            color="primary"
            hide-details
          />
          <v-switch
            v-model="form.onlyonce"
            label="保存后立即执行一次订阅巡检"
            color="warning"
            hide-details
          />
        </div>
      </v-card-text>
    </v-card>

    <!-- re0.me 网页 Cookie 配置（预留验收填写） -->
    <v-card variant="outlined">
      <v-card-title class="re0-card-heading">re0.me 网页 Cookie 会话（预留配置）</v-card-title>
      <v-card-text class="re0-field-stack">
        <div class="re0-two-col">
          <v-text-field
            v-model="form.re0_base_url"
            label="re0.me 站点地址"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model.number="form.re0_request_timeout"
            type="number"
            label="请求超时（秒）"
            density="compact"
            variant="outlined"
            hide-details
          />
        </div>
        <v-text-field
          v-model="form.re0_cookie"
          :type="showRe0Cookie ? 'text' : 'password'"
          :append-inner-icon="showRe0Cookie ? 'mdi-eye-off' : 'mdi-eye'"
          label="re0.me 浏览器 Cookie（验证时粘贴，不会写入日志）"
          hint="在浏览器登录 re0.me 后，从 DevTools 请求头复制完整 Cookie 串粘贴至此。"
          persistent-hint
          density="compact"
          variant="outlined"
          @click:append-inner="showRe0Cookie = !showRe0Cookie"
        />
        <v-switch
          v-model="form.re0_enable_browser_unlock"
          label="启用 MP V3 浏览器上下文辅助解锁（未解锁资源点击“确认解锁”时使用，绝不绕过验证码）"
          color="primary"
          density="compact"
          hide-details
        />
      </v-card-text>
    </v-card>

    <!-- 115 凭据复用与风控 -->
    <v-card variant="outlined">
      <v-card-title class="re0-card-heading">115 网盘凭据复用（优先 P115Disk → P115StrmHelper）</v-card-title>
      <v-card-text class="re0-field-stack">
        <div class="re0-switch-grid">
          <v-switch
            v-model="form.reuse_p115disk"
            label="优先复用 P115Disk 运行时客户端与 Cookie"
            color="primary"
            hide-details
          />
          <v-switch
            v-model="form.reuse_p115strmhelper"
            label="降级兼容读取 P115StrmHelper Cookie"
            color="primary"
            hide-details
          />
        </div>
        <div class="re0-three-col">
          <v-text-field
            v-model="form.p115disk_plugin_id"
            label="P115Disk 插件 ID"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model="form.p115strmhelper_plugin_id"
            label="P115StrmHelper 插件 ID"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model.number="form.p115_request_interval"
            type="number"
            step="0.5"
            label="115 调用最小间隔（秒）"
            density="compact"
            variant="outlined"
            hide-details
          />
        </div>
        <v-text-field
          v-model="form.u115_cookie"
          :type="show115Cookie ? 'text' : 'password'"
          :append-inner-icon="show115Cookie ? 'mdi-eye-off' : 'mdi-eye'"
          label="备用手动 115 Cookie（留空则自动复用上方插件）"
          hint="若 P115Disk 与 P115StrmHelper 均已配置，此处无需填写。"
          persistent-hint
          density="compact"
          variant="outlined"
          @click:append-inner="show115Cookie = !show115Cookie"
        />
      </v-card-text>
    </v-card>

    <!-- 转存目录与整理联动 -->
    <v-card variant="outlined">
      <v-card-title class="re0-card-heading">目标接收目录与整理联动</v-card-title>
      <v-card-text class="re0-field-stack">
        <div class="re0-two-col">
          <v-text-field
            v-model="form.default_target_dir"
            label="默认接收目录"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model="form.movie_target_dir"
            label="电影接收目录"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model="form.tv_target_dir"
            label="剧集接收目录"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model="form.anime_target_dir"
            label="动漫接收目录"
            density="compact"
            variant="outlined"
            hide-details
          />
        </div>
        <v-textarea
          v-model="customDirsText"
          label="额外自定义常用目录（每行一个 POSIX 路径，供界面快捷切换）"
          rows="2"
          density="compact"
          variant="outlined"
          hide-details
        />
        <v-switch
          v-model="form.auto_organize"
          label="转存成功后自动触发 MoviePilot 媒体整理（默认关闭，交由 MP / P115StrmHelper 监控自动接管）"
          color="primary"
          density="compact"
          hide-details
        />
      </v-card-text>
    </v-card>

    <!-- MP 订阅自动搜转与积分守卫 -->
    <v-card variant="outlined">
      <v-card-title class="re0-card-heading">MP 订阅自动搜转与积分安全守卫</v-card-title>
      <v-card-text class="re0-field-stack">
        <div class="re0-switch-grid">
          <v-switch
            v-model="form.auto_subscribe_enabled"
            label="启用 MP 订阅自动搜转"
            color="primary"
            hide-details
          />
          <v-switch
            v-model="form.auto_subscribe_on_added"
            label="新增 MP 订阅时立即延迟搜转"
            color="primary"
            hide-details
          />
        </div>
        <div class="re0-three-col">
          <v-text-field
            v-model="form.auto_subscribe_cron"
            label="定时巡检 Cron"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model.number="form.auto_max_points"
            type="number"
            min="0"
            label="自动消耗积分上限（0=仅免积分）"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model.number="form.auto_batch_limit"
            type="number"
            min="1"
            label="单次巡检最多转存条数"
            density="compact"
            variant="outlined"
            hide-details
          />
        </div>
        <v-text-field
          v-model="form.quality_priority"
          label="画质/规格优先级关键词（逗号分隔，越靠前权重越高）"
          density="compact"
          variant="outlined"
          hide-details
        />
        <div class="re0-two-col">
          <v-text-field
            v-model="form.include_keywords"
            label="必须包含关键词（可选，逗号分隔）"
            density="compact"
            variant="outlined"
            hide-details
          />
          <v-text-field
            v-model="form.exclude_keywords"
            label="排除关键词（逗号分隔）"
            density="compact"
            variant="outlined"
            hide-details
          />
        </div>
      </v-card-text>
    </v-card>

    <!-- 底部操作栏 -->
    <div class="re0-config-footer">
      <v-btn variant="text" @click="emit('close')">关闭</v-btn>
      <v-btn variant="tonal" @click="emit('switch')">前往操作页</v-btn>
      <v-spacer />
      <v-btn color="primary" prepend-icon="mdi-content-save" @click="handleSave">保存配置</v-btn>
    </div>
  </div>
</template>

<style scoped>
.re0-config-root {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 4px;
}

.re0-card-heading {
  font-size: 15px;
  font-weight: 600;
}

.re0-field-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.re0-switch-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 8px;
}

.re0-two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}

.re0-three-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
}

.re0-config-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-top: 4px;
}
</style>
