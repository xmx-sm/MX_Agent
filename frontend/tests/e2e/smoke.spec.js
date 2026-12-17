import { test, expect } from '@playwright/test'

const user = {
  id: 'u1',
  username: 'admin',
  nickname: '管理员',
  role: 'super_admin',
  is_platform_admin: true,
  tenant_id: 't1'
}

function envelope(data) {
  return JSON.stringify({ code: 200, data, msg: 'success' })
}

async function mockApi(page, overrides = {}) {
  await page.route('**/agent_scope/api/**', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname.replace('/agent_scope/api', '')
    if (overrides[path]) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: envelope(overrides[path](url, route))
      })
    }
    const defaults = {
      '/public/site': {
        site_name: 'MX_Agent',
        site_description: '企业 Agent 平台',
        allow_register: true
      },
      '/auth/login': {
        access_token: 'test-access',
        refresh_token: 'test-refresh',
        user
      },
      '/auth/me': { user, permissions: ['ai.use', 'dashboard', 'permissions.self', 'permissions.team'] },
      '/menus/mine': [],
      '/agent/config': {
        use_system_default: true,
        writer: 'user',
        source: 'system',
        system: {
          model: 'gpt-4o-mini', base_url: 'https://api.example.com/v1', api_key: '******',
          temperature: 0.7, max_tokens: 4096, context_window: 131072, stream: true,
          think: false, thinking_budget: 0, reasoning_effort: 'medium', memory_enabled: false,
          generation_configured: false, thinking_configured: false, system_prompt: ''
        },
        user: {
          provider: '', base_url: '', api_key: '', model: '', temperature: 0.7, max_tokens: 4096,
          context_window: 131072, stream: true, think: false, thinking_budget: 0,
          reasoning_effort: 'medium', memory_enabled: false, generation_configured: false,
          thinking_configured: false, structured_output_enabled: false, structured_output_fields: [],
          structured_output_profile_id: '', system_prompt: ''
        },
        effective: { structured_output_enabled: false, structured_output_fields: [] }
      },
      '/agent/providers': [],
      '/agent/structured-profiles': [],
      '/agent/credential-profiles': [],
      '/agent/api-keys': [],
      '/agent/async-tasks': [
        {
          task_id: 'task-1',
          status: 'succeeded',
          input: '处理订单异常事件',
          content: '已处理',
          structured_output: { summary: 'ok' },
          structured_error: '',
          profile_id: '',
          error: '',
          callback_status: 'sent',
          callback_url: 'https://example.com/cb',
          conversation_id: 'c1',
          created_at: '2026-12-16T12:00:00+00:00',
          finished_at: '2026-12-16T12:00:05+00:00'
        }
      ],
      '/agent/stats': { total_tokens: 0 }
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: envelope(defaults[path] ?? null)
    })
  })
}

test('登录页展示站点名并可提交登录', async ({ page }) => {
  await mockApi(page)
  await page.goto('/agent_scope/login')
  await expect(page.locator('.auth-title')).toHaveText('MX_Agent')
  await page.getByPlaceholder('用户名 / 昵称 / 邮箱 / 手机号').fill('admin')
  await page.getByPlaceholder('请输入密码').fill('000000')
  await page.getByRole('button', { name: /登\s*录/ }).click()
  await expect(page).toHaveURL(/\/agent_scope\/dashboard/)
})

test('Agent 设置展示 API Key 作用域入口与异步任务链接', async ({ page }) => {
  await page.addInitScript(([u]) => {
    localStorage.setItem('access_token', 'test-access')
    localStorage.setItem('refresh_token', 'test-refresh')
    localStorage.setItem('user', JSON.stringify(u))
    localStorage.setItem('permissions', JSON.stringify(['ai.use', 'dashboard', 'permissions.self']))
    localStorage.setItem('menus', JSON.stringify([]))
  }, [user])
  await mockApi(page)
  await page.goto('/agent_scope/agent-settings')
  await expect(page.locator('.page-title')).toHaveText('Agent 设置')
  await expect(page.getByRole('heading', { name: '独立 API Key' })).toBeVisible()
  await expect(page.getByRole('link', { name: '查看异步任务' })).toBeVisible()
  await page.getByRole('button', { name: '创建 API Key' }).click()
  await expect(page.getByText('允许调用工具')).toBeVisible()
  await expect(page.getByText('独立限流（每分钟调用次数，0 表示不限制）')).toBeVisible()
})

test('异步任务页面展示任务列表并可打开详情', async ({ page }) => {
  await page.addInitScript(([u]) => {
    localStorage.setItem('access_token', 'test-access')
    localStorage.setItem('refresh_token', 'test-refresh')
    localStorage.setItem('user', JSON.stringify(u))
    localStorage.setItem('permissions', JSON.stringify(['ai.use', 'dashboard']))
    localStorage.setItem('menus', JSON.stringify([]))
  }, [user])
  await mockApi(page)
  await page.goto('/agent_scope/agent-async-tasks')
  await expect(page.locator('.page-title')).toHaveText('异步调用任务')
  await expect(page.getByText('处理订单异常事件')).toBeVisible()
  await expect(page.getByText('已回调')).toBeVisible()
  await page.getByRole('button', { name: '详情' }).first().click()
  await expect(page.getByText('异步任务详情')).toBeVisible()
  await expect(page.getByText('task-1')).toBeVisible()
})


test('项目介绍页展示 MX_Agent 品牌与最新能力', async ({ page }) => {
  await page.goto('/agent_scope/profile/?lang=zh')
  await expect(page).toHaveTitle(/MX_Agent/)
  const body = await page.locator('body').innerText()
  expect(body).toContain('MX_Agent')
  expect(body).toContain('独立 API Key 与事件驱动')
  expect(body).toContain('结构化输出与配置快照')
  expect(body).not.toContain('Agent Scope')
})
