// =====================================================================================
// PamStealer hunt: stdin-fed JXA osascript -> outbound network connection (Cortex XDR XQL)
// Ref: https://www.jamf.com/blog/pamstealer-macos-infostealer-applescript-rust/
//
// Run each query on its own (paste one block at a time). Set the time range in the
// query builder (start with 30 days).
// =====================================================================================


// -------------------------------------------------------------------------------------
// Q1 - Main hunt: "osascript -l JavaScript" with no other args, joined to an outbound
//      connection made by that same osascript instance within 30 min.
// -------------------------------------------------------------------------------------
dataset = xdr_data
| filter agent_os_type = ENUM.AGENT_OS_MAC
    and event_type = ENUM.PROCESS
    and event_sub_type = ENUM.PROCESS_START
    and lowercase(action_process_image_name) = "osascript"
    and action_process_image_command_line ~= "^(?i)(\S*/)?osascript\s+-l\s+javascript\s*$"
| fields _time as proc_time, agent_id, agent_hostname,
         action_process_username as user,
         action_process_instance_id as osa_instance_id,
         action_process_image_command_line as osa_cmd,
         actor_process_image_name as parent_name,
         actor_process_command_line as parent_cmd,
         causality_actor_process_image_name as causality_name,
         causality_actor_process_command_line as causality_cmd
| join type = inner (
    dataset = xdr_data
    | filter agent_os_type = ENUM.AGENT_OS_MAC
        and event_type = ENUM.NETWORK
        and lowercase(actor_process_image_name) = "osascript"
        and action_remote_ip != null
        and not incidr(action_remote_ip, "10.0.0.0/8")
        and not incidr(action_remote_ip, "172.16.0.0/12")
        and not incidr(action_remote_ip, "192.168.0.0/16")
        and not incidr(action_remote_ip, "127.0.0.0/8")
        and not incidr(action_remote_ip, "169.254.0.0/16")
    | fields _time as net_time,
             agent_id as net_agent_id,
             actor_process_instance_id as net_instance_id,
             action_remote_ip as remote_ip,
             action_remote_port as remote_port,
             coalesce(dst_action_external_hostname, action_external_hostname) as remote_host
  ) as net net.net_agent_id = agent_id and net.net_instance_id = osa_instance_id
| filter net_time >= proc_time and timestamp_diff(net_time, proc_time, "MINUTE") <= 30
| comp min(proc_time) as first_seen,
       min(net_time) as first_conn,
       values(remote_ip) as remote_ips,
       values(remote_host) as remote_hosts,
       values(remote_port) as remote_ports,
       count() as conn_count
  by agent_hostname, user, osa_instance_id, osa_cmd, parent_name, parent_cmd, causality_name, causality_cmd
| sort desc first_seen


// -------------------------------------------------------------------------------------
// Q2 - Process-only sweep (broad). Every stdin-fed JXA osascript, with the parent command
//      line. The parent shell usually shows what was piped in (curl | ..., base64 -d | ...).
//      Use this to baseline MDM/admin noise before alerting on Q1.
// -------------------------------------------------------------------------------------
dataset = xdr_data
| filter agent_os_type = ENUM.AGENT_OS_MAC
    and event_type = ENUM.PROCESS
    and event_sub_type = ENUM.PROCESS_START
    and lowercase(action_process_image_name) = "osascript"
    and action_process_image_command_line ~= "^(?i)(\S*/)?osascript\s+-l\s+javascript\s*$"
| fields _time, agent_hostname, action_process_username,
         action_process_image_command_line,
         actor_process_image_name, actor_process_command_line,
         causality_actor_process_image_name, causality_actor_process_command_line
| comp count() as hits, values(agent_hostname) as hosts, min(_time) as first_seen, max(_time) as last_seen
  by actor_process_image_name, actor_process_command_line, causality_actor_process_image_name
| sort asc hits


// -------------------------------------------------------------------------------------
// Q3 - Network-only sweep: any osascript-owned outbound connection to a public IP.
//      Legit AppleScript usually shells out to curl, so osascript owning the socket is rare.
// -------------------------------------------------------------------------------------
dataset = xdr_data
| filter agent_os_type = ENUM.AGENT_OS_MAC
    and event_type = ENUM.NETWORK
    and lowercase(actor_process_image_name) = "osascript"
    and action_remote_ip != null
    and not incidr(action_remote_ip, "10.0.0.0/8")
    and not incidr(action_remote_ip, "172.16.0.0/12")
    and not incidr(action_remote_ip, "192.168.0.0/16")
    and not incidr(action_remote_ip, "127.0.0.0/8")
    and not incidr(action_remote_ip, "169.254.0.0/16")
| alter remote_host = coalesce(dst_action_external_hostname, action_external_hostname)
| fields _time, agent_hostname, actor_process_command_line, os_actor_process_command_line,
         causality_actor_process_command_line, action_remote_ip, action_remote_port, remote_host
| comp count() as conns, values(agent_hostname) as hosts, values(actor_process_command_line) as osa_cmds,
       min(_time) as first_seen, max(_time) as last_seen
  by action_remote_ip, remote_host, action_remote_port
| sort asc conns


// -------------------------------------------------------------------------------------
// Q4 - Newer-variant follow-on: stdin-fed JXA osascript that spawns a shell
//      (later PamStealer samples decode a blob in JXA and pipe it into zsh).
// -------------------------------------------------------------------------------------
dataset = xdr_data
| filter agent_os_type = ENUM.AGENT_OS_MAC
    and event_type = ENUM.PROCESS
    and event_sub_type = ENUM.PROCESS_START
    and lowercase(actor_process_image_name) = "osascript"
    and actor_process_command_line ~= "^(?i)(\S*/)?osascript\s+-l\s+javascript\s*$"
    and lowercase(action_process_image_name) in ("zsh", "sh", "bash", "curl", "base64", "python3", "osascript")
| fields _time, agent_hostname, action_process_username,
         actor_process_command_line as osa_cmd,
         action_process_image_name as child_name,
         action_process_image_command_line as child_cmd,
         causality_actor_process_command_line
| sort desc _time
