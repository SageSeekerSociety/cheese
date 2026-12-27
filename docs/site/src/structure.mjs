// The site's shape: which pages exist, in which section and group, in what
// order. Titles, summaries and bodies come from the Markdown in docs/manual/.
// Each user page is served at /docs/<slug>; each developer page at /docs/dev/<slug>.

// [key, tab label, icon, groups: [group label, [slug, ...]]]
export const SECTIONS = [
  ['start', '开始使用', 'rocket', [['入门', ['overview', 'quickstart', 'working-with-cheese', 'apps']]]],
  // One tutorial teaches one task, step by step; grouped by what the task is about.
  ['tutorials', '教程', 'bulb', [
    ['组队协作', ['team-project', 'join-a-team', 'invite-to-project']],
    ['做题目', ['solve-a-challenge', 'ask-about-a-challenge', 'team-challenge', 'resubmit']],
    ['出题目', ['publish-a-challenge', 'guide-the-teammate']],
    ['成果', ['publish-a-site']],
    ['工作电脑', ['use-your-computer']],
    ['扩展芝士', ['connect-a-service', 'add-a-skill']],
  ]],
  ['features', '功能说明', 'layers', [
    ['协作', ['teams', 'projects', 'rooms', 'agents', 'tasks', 'inbox', 'routines']],
    ['交付', ['files', 'submissions', 'accept', 'sites']],
    ['教学', ['challenges', 'spaces']],
    ['资源', ['environment', 'devices', 'models', 'quota', 'rewards', 'feedback']],
    ['扩展', ['connections', 'skills']],
    ['账号', ['account']],
  ]],
  ['faq', '常见问题', 'info', [['排障', ['troubleshooting']]]],
]

// Developer pages live in docs/manual/dev/. Pages whose slug starts with `ref-`
// or `by-` are generated at build time (see gen/), not written by hand.
export const DEV = [
  ['导读', ['overview', 'turn', 'delivery']],
  ['会话与骨架', ['session', 'harness', 'context', 'ref-prompt', 'memory', 'skills', 'mcp', 'remote-mcp', 'cli', 'doc-agent']],
  ['模型与计费', ['llm', 'metering-proxy', 'gateway', 'admission', 'billing', 'assistant']],
  ['机器与执行', ['machines', 'execution', 'judge', 'preview', 'sites', 'local-fs', 'cleanup']],
  ['交付与成果', ['tasks', 'accept', 'forge', 'documents', 'library', 'boards']],
  ['协作', ['teams', 'spaces', 'notifications', 'feedback', 'routine', 'integrations']],
  ['平台与安全', ['auth', 'seats', 'admins', 'run-records', 'session-records', 'architecture', 'backend-app', 'frontend', 'arch-metrics', 'scenes', 'feature-stats']],
  ['部署与运维', ['topology', 'data', 'ci', 'docs-site', 'deploy-scripts']],
  ['参考（自动生成）', ['ref-cli', 'ref-env', 'ref-ci', 'ref-components']],
  ['索引（自动生成）', ['by-path']],
]

// Pages that moved; their old URLs keep working. A target may name a section
// (`page#anchor`); the old URL's own #fragment is then dropped, since it named a
// section of the old page. A key that names a section (`page#anchor`) is a
// section that moved off a page that still exists: that page sends the old
// #fragment on to the target.
const SPACE_SECTIONS = ['spaces', 'create', 'join-link', 'members', 'publish', 'audit', 'participants', 'space-library', 'teaching']
export const REDIRECTS = {
  compute: 'devices',
  members: 'teams',
  'split-work': 'team-project',
  'review-changes': 'working-with-cheese#review-result',
  ...Object.fromEntries(SPACE_SECTIONS.map((a) => [`challenges#${a}`, a === 'spaces' ? 'spaces' : `spaces#${a}`])),
  // 设备与环境 was split: choosing an environment moved to its own page.
  ...Object.fromEntries(['topic-environment', 'cloud-busy'].map((a) => [`devices#${a}`, `environment#${a}`])),
  // 团队的模型连接 moved off 自有设备 to a page of its own.
  ...Object.fromEntries(
    ['own-claude-code', 'own-claude-code-connections', 'own-claude-code-account', 'own-claude-code-model-service'].map(
      (a) => [`devices#${a}`, `models#${a}`]
    )
  ),
  // 频道 was tightened: the routine-run section became its own page, and two sections folded into others.
  'rooms#routine-runs': 'routines#runs',
  'rooms#channel-overview': 'rooms#topic-layout',
  'rooms#join-channel': 'rooms#create-topic',
  'rooms#topic-runtime': 'rooms#topic-members',
}

// Hand-picked highlights per release, [text, PR]. The full list comes from git.
export const HIGHLIGHTS = {
  unreleased: {
    feat: [['可以选择 Claude Opus 5.5 作为 AI 队友的模型', 1710], ['实名信息集中到一个页面，能查看、修改和删除', 1711], ['个人主页合为一页，取消「关注」', 1716], ['话题里可以回复某条消息，输入框会带上被回复的内容', 1743]],
    imp: [['聊天栏的消息分组、行距和动效重做', 1738], ['首屏更轻，改用系统字体，打开更快', 1742], ['一轮运行失败时说明发生了什么，房间里可以一键重试', 1727], ['后端发版时，正在运行的芝士会交接给新版本，不再中断', 1733]],
    fix: [['团队工作区滚动不再丢失位置', 1726], ['条款与隐私页可以正常滚动', 1722], ['预览失败时说明是哪一页出错，而不是留白', 1628]],
  },
  '0.18.0': {
    feat: [['课程：按单元排成时间线，测验挂在周上，课程成员与分组', 1457], ['空间：创建和审核题目板，学习标签页能看到学生卡在哪', 1400], ['项目网站：把项目交付里的网页发布成私有网站', 770], ['团队额度：团队配额、项目默认值，话题里可以选用', 731], ['每个 AI 队友有了自己的私聊', 904], ['采纳即合并：验收通过就当场合并', 726], ['项目运行环境可以配置，安装失败能恢复', 734], ['在自己电脑上按目录授权芝士访问文件', 1294], ['修改已有的 Word、PPT、Excel 文件不丢格式', 1146], ['云机器支持挂起和恢复', 1438], ['「帮助与反馈」菜单，反馈可以搜索、点赞和评论', 1441]],
    imp: [['首页直接显示「我手上有什么事」', 1321], ['有事等你处理时会通知你', 1102], ['芝士读网页改走平台受控的通道', 901], ['后端发版不停机', 698], ['手机上空间和团队直接放在页面上，支持安装到桌面', 1152], ['看板自动推导进度，并说明轮到谁', 659]],
    fix: [],
  },
  '0.17.0': {
    feat: [['原有平台与 AI 队友层合并为同一个平台', 46]],
  },
}
