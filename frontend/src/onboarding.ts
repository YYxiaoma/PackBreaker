export type TourPlacement =
  | 'top'
  | 'top-start'
  | 'top-end'
  | 'bottom'
  | 'bottom-start'
  | 'bottom-end'
  | 'left'
  | 'left-start'
  | 'left-end'
  | 'right'
  | 'right-start'
  | 'right-end';

export interface TourStepDefinition {
  key: string;
  title: string;
  description: string;
  /** CSS 选择器；空串表示居中展示、不指向具体元素。 */
  target: string;
  placement?: TourPlacement;
}

export const TOUR_STEPS: readonly TourStepDefinition[] = [
  {
    key: 'welcome',
    title: '欢迎使用 PackBreaker',
    description:
      '它把拆包 → 搜站 → 内容验证 → 文件复用 → 辅种串成一条可审核、可恢复的流水线。先用半分钟熟悉界面；首次配置跟着总览的「快速上手」逐项完成即可。',
    target: '',
  },
  {
    key: 'checklist',
    title: '「快速上手」清单',
    description:
      '这里按推荐顺序列出首次配置的关键动作：站点、下载器、IYUU、拆包任务和一次试运行。每完成一项会自动打勾，点击条目可直接前往对应页面。',
    target: '[data-tour="getting-started"]',
    placement: 'bottom',
  },
  {
    key: 'navigation',
    title: '五个区域，一条主线',
    description:
      '左侧导航分为总览、任务中心、监控中心、配置中心和系统管理；顶栏搜索框也可以直达任意功能页。',
    target: '[data-tour="nav"]',
    placement: 'right',
  },
  {
    key: 'config',
    title: '首次使用：先配置',
    description:
      '在「配置中心」完成 CookieCloud/站点、下载器与 IYUU 配置。站点和下载器连接测试通过后，上手清单会自动打勾。',
    target: '[data-tour="nav-config"]',
    placement: 'right',
  },
  {
    key: 'tasks',
    title: '配置完成后：去执行',
    description:
      '「任务中心」包含数据拆包、数据去重和辅种任务。建议先创建一个拆包任务，再用「试运行」体验只记录、不写入下载器的完整流程。',
    target: '[data-tour="nav-tasks"]',
    placement: 'right',
  },
  {
    key: 'publish',
    title: '发种任务：一种多站 / 一站多种 / 自制发种',
    description:
      '「任务中心 → 发种任务」里可以：把 1 个种子发到多个站点（一种多站）、把之前发过的多个种子一次转到新站（一站多种），或对本地影片制种后发布（自制发种）。列表操作有「审核」「队列」「删除」；已有站点发布中或已发布的任务不可再审核。',
    target: '',
  },
  {
    key: 'publish-review',
    title: '审核页与发布队列',
    description:
      '打开审核页检查 AI 修正标注（可逐字段还原）、默认 5 张截图与预检结果，勾选目标站后确认发布；发布记录在「队列」中查看，失败或加种失败可以重试。发种配置在「配置中心 → 发种配置」。',
    target: '',
  },
  {
    key: 'account',
    title: '搜索、通知与管理员菜单',
    description:
      '顶栏可以搜索功能页、查看站内通知；管理员菜单里可以切换主题、修改密码，也能随时点击「新手引导演示」重播本引导。',
    target: '[data-tour="user-menu"]',
    placement: 'bottom-end',
  },
];

/** 隐藏只在全部完成时生效：若之后配置回退（如删除站点/任务），卡片自动重新出现。 */
export function isChecklistVisible(
  checklist: { all_completed: boolean } | null,
  preferences: { checklist_hidden: boolean } | null,
): boolean {
  if (!checklist) return false;
  return !(preferences?.checklist_hidden && checklist.all_completed);
}

export function filterAvailableSteps(
  steps: readonly TourStepDefinition[],
  isTargetVisible: (selector: string) => boolean,
): TourStepDefinition[] {
  return steps.filter((step) => !step.target || isTargetVisible(step.target));
}

/** 目标不存在或不可见（如窄屏折叠的侧栏）时自动剔除该步，避免引导指向空白处。 */
export function buildTourSteps(doc: Document = document): TourStepDefinition[] {
  const view = doc.defaultView ?? window;
  return filterAvailableSteps(TOUR_STEPS, (selector) => {
    const element = doc.querySelector<HTMLElement>(selector);
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return false;
    // 折叠到视口外（如窄屏隐藏侧栏）同样视为不可见，避免引导指向屏幕外。
    return (
      rect.right > 0 &&
      rect.bottom > 0 &&
      rect.left < view.innerWidth &&
      rect.top < view.innerHeight
    );
  });
}
