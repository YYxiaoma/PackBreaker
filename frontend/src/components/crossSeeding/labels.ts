export const RUN_RESULT_LABELS: Record<string, string> = {
  SUCCESS: '成功',
  EXISTS: '已存在',
  FAILED: '失败',
  SKIPPED: '跳过',
  DRY_RUN: '试运行命中',
  PENDING_RECONCILE: '待对账',
};

export function runResultTagType(value: string | null): 'success' | 'warning' | 'danger' | 'info' {
  if (value === 'SUCCESS') return 'success';
  if (value === 'EXISTS' || value === 'SKIPPED') return 'info';
  if (value === 'FAILED') return 'danger';
  if (value === 'PENDING_RECONCILE') return 'warning';
  return 'info';
}
