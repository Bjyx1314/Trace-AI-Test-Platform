import { Result, Button } from 'antd'

export default function Unauthorized() {
  return (
    <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh' }}>
      <Result
        status="403"
        title="未授权访问"
        subTitle="请使用已配置的登录方式进入 TraceAI Test Platform，或联系管理员获取权限。"
        extra={
          <Button type="primary" onClick={() => window.history.back()}>
            返回
          </Button>
        }
      />
    </div>
  )
}
