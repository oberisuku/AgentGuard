/**
 * 审批端口接口（F-014 / T-214）。
 *
 * CodeArts 当前由 Hub 保存申请，操作者通过独立 CLI 处理。
 * 此接口保留给 D-2 后续决定的宿主原生审批适配：
 * - 接口把「询问」与「等待」解耦，后续可接 IDE 弹窗、HTTP answerer 或 TTY；
 * - 审计字段来源固定为：approval_asked / approval_decided / operator / approval_reason。
 */

export type ApprovalDecision = 'confirm' | 'reject' | 'cancel' | 'timeout';

export interface ApprovalRequest {
  tool: string;
  path?: string;
  operation?: 'read' | 'write';
  reason: string;
  sessionID?: string;
}

export interface ApprovalPort {
  /** 端口类型标识（tty / gui / http），用于审计与能力协商。 */
  readonly kind: string;
  /** 发起一次审批请求；实现方负责超时/取消语义。 */
  request(req: ApprovalRequest): Promise<ApprovalDecision>;
}
