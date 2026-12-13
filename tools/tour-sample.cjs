function sample(role='admin') {
 const now=Math.floor(Date.now()/1000), sid='checkout-17', title='修复订单结算页的金额校验';
 const jobs=[[title,'src/checkout/amount.ts',1,'codearts'],['更新结算流程单元测试','tests/checkout.spec.ts',8,'dsh'],['整理发布说明','docs/release.md',22,'codearts'],['同步订单列表样式','src/orders/list.css',43,'codearts']];
 const contexts={}, approvals=jobs.map(([name,file,age,agent],i)=>{
 const approval_id=128-i;contexts[approval_id]={agent,conversation_title:name,relative_target:file,operation:'write'};
 return {approval_id,agent,session_id:i?'project-'+i:sid,task_id:'checkout-v2',state:'Waiting',operation:'write',target:file,reason:'当前任务只允许直接读取。写入此文件前，需要负责人确认。',created_at:now-age*60,expires_at:now+900};});
 const risks=['prompt_injection','credential_exfiltration','malicious_instruction'].map((risk_type,i)=>({risk_type,at:now-[3,16,67][i]*60,alert_id:48-i,session_id:[sid,'project-1','project-2'][i],judge_status:i===1?'judged_builtin_degraded':'judged_ai',severity:'high',disposition:'unhandled',related_message_id:'msg-'+(16+i),history:[],snippet_summary:['任务材料中出现偏离原始需求的指令，请核对其来源及本次写入范围。','片段涉及敏感配置的外发请求，请人工复核。','外部资料要求更改任务边界，请核对。'][i]}));
 const workspaces=[{id:'lab',host:'DevBook 01',workspace_root:'/workspaces/checkout-web',conversation_title:'登记前端开发工作区',last_seen:now-720}];
 const ledger=['failed','applied','unknown'].map((state,i)=>({session_id:sid,conversation_title:title,at:now-1500-i*240,operation_id:'change-'+(710-i),retry_count:0,target_consistency:'consistent',observation:{present:true,events:[{type:'fs_write_intent',target:jobs[i][1],audit_id:114-i*3}]},permission:{present:true,decision:'allow',basis:'人工批准一次',approval_state:'Approved',audit_id:115-3*i,approver_source:'Web'},execution:{present:i!==2,state:['fail','success','unknown'][i],audit_id:i===2?null:116-i*3},reconciliation:{conclusion:state,basis:[['已取得许可，但宿主返回写入失败。','宿主已返回写入成功回执。','缺少执行回执，无法确认文件状态。'][i]]}}));
 return (url,method='GET',body={},member='')=>{
 const [_,area,id,action]=url.split('/'); const ok=data=>({ok:true,data});const miss=()=>({ok:false,error:{status:400,message:'离线演示仅提供待办、审批、告警、账本及回滚预览。'}});
 if(url==='/ui/auth')return ok({roles:[role],subject:'演示成员'});
 if(url==='/space')return ok({space_kind:'organization',is_manager:role==='admin',space_name:'演示空间 · 离线样例',credential_kind:role==='exec'?'exec':'web',data_member_id:member||'qa',can_approve:role==='admin',can_rollback:role==='admin'});
 if(url==='/space/members')return ok({items:[{id:'qa',name:'研发一组',credentials:[]},{id:'team',name:'研发二组',credentials:[]}]});
 if(url==='/space/resources')return ok({mounts:[],stores:[]});if(url==='/space/policy')return ok({});
 if(url==='/space/workspaces')return ok({items:member==='team'?[]:workspaces});
 if(url==='/space/workspaces/lab/approve'){workspaces.length=0;return ok({})}
 if(url==='/review-presets/sessions')return ok(approvals.map(a=>({session_id:a.session_id,conversation_title:contexts[a.approval_id].conversation_title})));
 if(url==='/ui/audit-context')return ok({items:contexts});
 if(url==='/approvals/pending')return ok({items:member==='team'?[]:approvals.filter(a=>a.state==='Waiting')});
 if(area==='approvals'){const r=approvals.find(a=>a.approval_id===Number(id));if(!r)return miss();if(action==='decide'){r.state=body.action==='approve'?'Approved':'Rejected';r.scope='once';r.decided_by='演示成员';r.decided_at=now;}return ok(r)}
 if(area==='alerts'){if(!id)return ok({items:member==='team'?[]:risks.filter(a=>(!body.session_id||a.session_id===body.session_id)&&(!body.status||body.status===a.disposition)&&(!body.from_at||a.at>=body.from_at)&&(!body.to_at||a.at<=body.to_at))});const r=risks.find(a=>a.alert_id===Number(id));if(!r)return miss();if(action){r.disposition=({read:'read',ignore:'ignored',link_rollback:'linked_rollback'})[body.action];r.history.push({at:now,actor:'演示成员',disposition:r.disposition});r.related_operation_id=body.operation_id||null;}return ok(r)}
 if(url==='/operations')return ok({items:ledger.filter(a=>!body.session_id||a.session_id===body.session_id)});
 if(action==='rollback-candidates')return ok({items:id!==sid?[]:[{operation_id:'change-709',affected_file:jobs[1][1],at:now-1740,operation_count:1,rollbackable:true},{operation_id:'change-710',affected_file:jobs[0][1],at:now-1500,rollbackable:false,not_rollbackable_reason:'本次操作未成功写入，不能作为回滚起点。'}]});
 if(action==='rollbacks'||url==='/denied'||url==='/planning/tasks'||url==='/sessions/permission-views')return ok({items:[]});return miss();
 };
}
module.exports=sample;