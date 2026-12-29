# T13 · Trích log thực thi

Ngày 14/12/2026 · nền 8aa3582. Thời gian 2027 trong test policy là đồng hồ fixture. Bỏ đường dẫn cá nhân, UUID Pipe, dữ liệu đăng nhập và dòng HTTP không liên quan. Mỗi mục là trích đoạn từ lần chạy, không phải log minh họa.

## Host và đối chứng Pipe không dùng Agent

```text
Windows-11-10.0.26300-SP0 3.12.10 admin False
stdlib Listener AF_PIPE created
stdlib Client AF_PIPE FileNotFoundError [WinError 2] The system cannot find the file specified
```

## Mất báo cáo Tray và kiểm tra quyền đo WTS

```text
2026-12-14T00:35:03.011337 tray-loss
2026-12-14 00:35:09,311 ERROR Tray icon not ready or activity report stale
Tray fixture lost, expected stop (6,9]s actual=6.115s stopped=True
PASS
2026-12-14T00:35:09.874224 quota
    is_session_locked()
    raise ctypes.WinError(ctypes.get_last_error())
PermissionError: [WinError 5] Access is denied.
```

## Regression · agent

```text
test_native_rejects_stale_process_identity (test_app_control.AppControlTests.test_native_rejects_stale_process_identity) ... ok
test_real_hash_block_survives_executable_rename_and_reaches_ipc (test_app_control.AppControlTests.test_real_hash_block_survives_executable_rename_and_reaches_ipc) ... 2026-12-14 00:36:10,935 INFO App enforcement rule=lab-rule pid=30952 outcome=terminated
ok
test_transaction_rollback_and_atomic_state_commit (test_policy_cache.EventQueueTests.test_transaction_rollback_and_atomic_state_commit) ... ok
test_dpapi_roundtrip_and_tamper (test_service_storage.ServiceStorageTests.test_dpapi_roundtrip_and_tamper) ... ok
test_managed_acl_requires_only_system_and_admin (test_service_storage.ServiceStorageTests.test_managed_acl_requires_only_system_and_admin) ... ok
test_native_acl_creation_when_elevated (test_service_storage.ServiceStorageTests.test_native_acl_creation_when_elevated) ... skipped 'Native ProgramData ACL provisioning requires an elevated administrator'
test_recovery_configuration_and_readback (test_t04_rules_and_config.ServiceConfigTests.test_recovery_configuration_and_readback) ... ok
test_domain_boundary_nt6_and_priority (test_t07_runtime.T07RuntimeTests.test_domain_boundary_nt6_and_priority) ... ok
test_failed_rollback_retains_backup_marker_and_closes_dns_listeners (test_t07_runtime.T07RuntimeTests.test_failed_rollback_retains_backup_marker_and_closes_dns_listeners) ... ok
test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes (test_t07_runtime.T07RuntimeTests.test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes) ... skipped 'Windows PowerShell execution policy blocks .ps1 files; no bypass enabled'
test_windows_lease_apply_restore_and_watchdog_eof_are_mocked (test_t07_runtime.T07RuntimeTests.test_windows_lease_apply_restore_and_watchdog_eof_are_mocked) ... 2026-12-14 00:36:29,430 INFO Windows DNS lease restored; original backup retained
test_missing_icon_suppresses_activity_even_after_startup (test_tray_readiness.TrayReadinessTests.test_missing_icon_suppresses_activity_even_after_startup) ... ok
test_shell_probe_matches_installed_pystray_notification_id (test_tray_readiness.TrayReadinessTests.test_shell_probe_matches_installed_pystray_notification_id) ... ok
test_real_https_wss_pin_before_headers (test_ws_client.AgentTLSTests.test_real_https_wss_pin_before_headers) ... 2026-12-14 00:36:30,135 INFO connection open
ok
ERROR: test_rejects_wrong_user_or_wrong_session_after_read (test_secure_pipe_native.SecurePipeNativeTests.test_rejects_wrong_user_or_wrong_session_after_read) (wrong_user=True)
FileNotFoundError: [WinError 2] The system cannot find the file specified.
ERROR: test_rejects_wrong_user_or_wrong_session_after_read (test_secure_pipe_native.SecurePipeNativeTests.test_rejects_wrong_user_or_wrong_session_after_read) (wrong_user=False)
FileNotFoundError: [WinError 2] The system cannot find the file specified.
ERROR: test_repeated_roundtrip_and_wakeup (test_secure_pipe_native.SecurePipeNativeTests.test_repeated_roundtrip_and_wakeup)
FileNotFoundError: [WinError 2] The system cannot find the file specified.
FAIL: test_agent_secure_mode_counts_and_stops_with_idle_client (test_secure_pipe_native.SecurePipeNativeTests.test_agent_secure_mode_counts_and_stops_with_idle_client)
FileNotFoundError: [WinError 2] The system cannot find the file specified.
AssertionError: ["PermissionError(13, 'Access is denied.', None, 5)"]
Ran 131 tests in 20.850s
FAILED (failures=1, errors=3, skipped=2)
T13 rollback -10800s 598.0 598.0 ['WARNING:root:policy_clock_rollback detected; quota remains restricted']
T13 simulated hour expected=3180 actual=3179.794
T13 HTTPS/WSS mismatch rejected before headers; correct pin accepted
```

## Regression · integration

```text
FAIL: test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe (test_t07_emergency_commands.T07EmergencyCommandsLiveAgentTests.test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe)
AssertionError: False is not true : []
Ran 24 tests in 32.309s
FAILED (failures=1)
```

## Regression · server

```text
Ran 6 tests in 0.296s
OK
```

## Regression · ui

```text
Ran 5 tests in 0.064s
OK
```

## DNS wire · UDP và TCP, cùng danh sách

```text
2026-12-14T00:29:49.110390 dns
udp mangxahoi-demo-01.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-02.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-03.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-04.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-05.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-06.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-07.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-08.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-09.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-10.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-11.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-12.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-13.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-14.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-15.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-16.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-17.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-18.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-19.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-20.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-21.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-22.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-23.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-24.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-25.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-26.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-27.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-28.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-29.example.net expected REFUSED actual REFUSED PASS
udp mangxahoi-demo-30.example.net expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-01.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-02.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-03.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-04.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-05.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-06.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-07.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-08.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-09.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-10.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-11.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-12.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-13.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-14.example.org expected REFUSED actual REFUSED PASS
udp khongphuhop-sim-15.example.org expected REFUSED actual REFUSED PASS
udp dns.google expected REFUSED actual REFUSED PASS
udp cloudflare-dns.com expected REFUSED actual REFUSED PASS
udp dns.quad9.net expected REFUSED actual REFUSED PASS
udp doh.opendns.com expected REFUSED actual REFUSED PASS
udp dns.adguard-dns.com expected REFUSED actual REFUSED PASS
udp portal-truonghoc-01.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-02.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-03.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-04.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-05.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-06.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-07.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-08.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-09.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp portal-truonghoc-10.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp thuvien-so-11.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp thuvien-so-12.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp thuvien-so-13.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp thuvien-so-14.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp thuvien-so-15.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp hoctructuyen-16.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp hoctructuyen-17.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp hoctructuyen-18.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp hoctructuyen-19.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp hoctructuyen-20.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
udp a.mangxahoi-demo-01.example.net expected REFUSED actual REFUSED PASS
udp notmangxahoi-demo-01.example.net expected 192.0.2.1 actual 192.0.2.1 PASS
udp www.google.com expected forcesafesearch.google.com. actual forcesafesearch.google.com. PASS
udp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
tcp mangxahoi-demo-01.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-02.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-03.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-04.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-05.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-06.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-07.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-08.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-09.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-10.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-11.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-12.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-13.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-14.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-15.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-16.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-17.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-18.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-19.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-20.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-21.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-22.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-23.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-24.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-25.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-26.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-27.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-28.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-29.example.net expected REFUSED actual REFUSED PASS
tcp mangxahoi-demo-30.example.net expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-01.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-02.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-03.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-04.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-05.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-06.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-07.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-08.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-09.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-10.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-11.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-12.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-13.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-14.example.org expected REFUSED actual REFUSED PASS
tcp khongphuhop-sim-15.example.org expected REFUSED actual REFUSED PASS
tcp dns.google expected REFUSED actual REFUSED PASS
tcp cloudflare-dns.com expected REFUSED actual REFUSED PASS
tcp dns.quad9.net expected REFUSED actual REFUSED PASS
tcp doh.opendns.com expected REFUSED actual REFUSED PASS
tcp dns.adguard-dns.com expected REFUSED actual REFUSED PASS
tcp portal-truonghoc-01.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-02.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-03.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-04.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-05.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-06.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-07.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-08.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-09.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp portal-truonghoc-10.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp thuvien-so-11.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp thuvien-so-12.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp thuvien-so-13.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp thuvien-so-14.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp thuvien-so-15.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp hoctructuyen-16.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp hoctructuyen-17.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp hoctructuyen-18.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp hoctructuyen-19.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp hoctructuyen-20.edu.vn expected 192.0.2.1 actual 192.0.2.1 PASS
tcp a.mangxahoi-demo-01.example.net expected REFUSED actual REFUSED PASS
tcp notmangxahoi-demo-01.example.net expected 192.0.2.1 actual 192.0.2.1 PASS
tcp www.google.com expected forcesafesearch.google.com. actual forcesafesearch.google.com. PASS
tcp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
PASS
```

## Kiểm tra cách ly cấu hình VM, không khởi động SCM

```text
isolated config PASS, missing data_dir / external / paired rejected
```

## SHA-256 · nội dung chuẩn hóa LF

```text
5d419f205f3e335ae009044c7ccdf2fe21721dd7362bd1a31027b532ec899a87  agent/ogk_agent/ipc/server.py
7ef94e1416966b887935d63adf3c778d4e2b8d72a30e1bbcceb92a8ca00ca4cf  agent/ogk_agent/network/http_client.py
6455de6f29ce3b3911108804841eb7ec05deb733960034af41e165e005ee481e  agent/ogk_agent/network/tls.py
ced0350ba05fbc12cdf615fde4bfdb23a6367f3ff143edda309dda345e68286c  agent/ogk_agent/network/ws_client.py
715d4ed20078045cd1eb65a9d5669ad17d0867e7ca9e7dad1a359283f4191308  agent/ogk_agent/service/console.py
3dffaf92aa43040b28675b184f8d38d87c7783ab0ff230de47e1e8a7c3faf78f  agent/ogk_agent/service/storage_location.py
6105033f426ebaaf773b3517a3567add7dfc9947d05cff0a94d7d39d4adcdbe2  agent/ogk_agent/service/windows_service.py
01764bb6db28df1fae785e2ded1c6b489e755a9f1d25994c740756b663498b19  agent/ogk_agent/tray/activity.py
b31a22182374b6b331f6e7dd77a709cdc2215697ae5478b69302f5a16ef6c54d  agent/ogk_agent/tray/tray_ui_custom.py
380f6407feed9d8af06c771faf97a62d7b8a94cfce737e7058696230c68de31d  data/classification/domains_classification.json
20ab0d15d963cd2f1ad21e0634db87444844363290eb4ae8a30c31b3441b229e  data/test_domains/test_domains_w2.json
7787f596308ddc81870f091ecd290c8ca54cc3890b054f94673c03d7f4315aba  scripts/t13_lab.py
139c59d541d1da0970c9623bebcdda5f52eb64af563cf13249ac91398f193fbb  scripts/verify_t13.py
d13abdca3cc64f1886d6961510d8182e68d95c2d31ea9905efed460ca9508b1b  tests/agent/test_policy_expiry.py
e92088212c5df84b1103d768b980f41192345bf65f1fd7b5c105b90e2256dc7e  tests/agent/test_service_storage.py
dc70e556e57623c799dd136efd44fd4bea950b2d4827cababb4fe0d695105d67  tests/agent/test_t04_rules_and_config.py
8bcfb93725f095cabacbb41cb716eff40c0f4373c5ef317b09b0e12971bf7c8a  tests/agent/test_tray_readiness.py
1b2f1fb0e8afcc8e12596aa68c9f9958188292e5f29844d22820aca73829dd51  tests/agent/test_ws_client.py
```

## Hai lượt Windows ngoài sandbox · 14/12/2026

### OGK-T13-results-fmhcss1i

```text
test_secure_pipe_native
Ran 3 tests in 3.880s
OK
Native Policy -> Counter -> IPC blocked request: 2.000s (no desktop lock)
test_t07_runtime
test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes (test_t07_runtime.T07RuntimeTests.test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes) ... skipped 'Windows PowerShell execution policy blocks .ps1 files; no bypass enabled'
ERROR: test_failed_rollback_retains_backup_marker_and_closes_dns_listeners (test_t07_runtime.T07RuntimeTests.test_failed_rollback_retains_backup_marker_and_closes_dns_listeners)
PermissionError: [WinError 10013] An attempt was made to access a socket in a way forbidden by its access permissions
ERROR: test_listener_group_closes_and_releases_lab_port (test_t07_runtime.T07RuntimeTests.test_listener_group_closes_and_releases_lab_port)
PermissionError: [WinError 10013] An attempt was made to access a socket in a way forbidden by its access permissions
Ran 13 tests in 0.745s
FAILED (errors=2, skipped=1)
test_t07_emergency_commands
2026-12-14 08:14:02,030 INFO Verified Policy v3 queued
FAIL: test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe (test_t07_emergency_commands.T07EmergencyCommandsLiveAgentTests.test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe)
AssertionError: False is not true
Ran 3 tests in 10.469s
FAILED (failures=1)
test_service_storage
test_native_acl_creation_when_elevated (test_service_storage.ServiceStorageTests.test_native_acl_creation_when_elevated) ... skipped 'Native ProgramData ACL provisioning requires an elevated administrator'
Ran 8 tests in 0.462s
OK (skipped=1)
```

### OGK-T13-results-r5q4ae1g

```text
test_secure_pipe_native
Ran 3 tests in 3.431s
OK
Native Policy -> Counter -> IPC blocked request: 2.000s (no desktop lock)
test_t07_runtime
test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes (test_t07_runtime.T07RuntimeTests.test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes) ... skipped 'Windows PowerShell execution policy blocks .ps1 files; no bypass enabled'
Ran 13 tests in 2.021s
OK (skipped=1)
test_t07_emergency_commands
2026-12-14 08:14:52,235 INFO Verified Policy v3 queued
FAIL: test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe (test_t07_emergency_commands.T07EmergencyCommandsLiveAgentTests.test_real_agent_ws_lock_unlock_add_time_under_5s_and_restart_safe)
AssertionError: False is not true
Ran 3 tests in 10.107s
FAILED (failures=1)
test_service_storage
test_native_acl_creation_when_elevated (test_service_storage.ServiceStorageTests.test_native_acl_creation_when_elevated) ... skipped 'Native ProgramData ACL provisioning requires an elevated administrator'
Ran 8 tests in 0.355s
OK (skipped=1)
```

### Chạy lại sau sửa · trong sandbox

Emergency dùng WebSocket, HTTP và SQLite thật với IPC thay bằng TCP loopback trong bản sao riêng. Cột lần lượt là version, state, quota_seconds, blocked_reason, quota_exhausted, lock_requested.

```text
Trước sửa
(3, 'blocked', 0, 'policy_unconfirmed', True, True)
Sau sửa
(3, 'blocked', 0, 'quota_exhausted', True, True)
(3, 'active', 902.0619999999999, None, False, False)
Ran 3 tests in 6.004s
OK

Runtime + storage
Ran 22 tests in 2.500s
OK (skipped=2)

udp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
tcp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
PASS
```

SHA-256 của ba file thay đổi bổ sung, chuẩn hóa LF

```text
9d46852017ff51ffbcf69757cbafd041d7aef06b17ed40707740345ecc277ad9  agent/ogk_agent/dns/transport.py
a2c3cc85a0374fd7162e9a43c95d947c1362da42e0e46a511256f616bd90809c  tests/agent/test_t07_runtime.py
1d75a7152e334750483fd6abcf376ee6a25cca9dd869f1e92949d2792f8afea7  tests/integration/test_t07_emergency_commands.py
```

## Windows sau sửa · OGK-T13-results-yto0nlgg

Trích từ 8 log unittest và 2 bài lab. Các lượt trước giữ nguyên để đối chiếu.

```text
dns.log
2026-12-14T08:21:15.410962 dns
udp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
tcp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
PASS

test_policy_expiry.log
2026-12-14T08:20:52.965011 test_policy_expiry
Ran 8 tests in 8.923s
OK
T13 rollback -10800s 598.0 598.0 ['WARNING:root:policy_clock_rollback detected; quota remains restricted']

test_secure_pipe_native.log
2026-12-14T08:20:46.077737 test_secure_pipe_native
Ran 3 tests in 3.430s
OK
Native Policy -> Counter -> IPC blocked request: 2.000s (no desktop lock)

test_service_storage.log
2026-12-14T08:20:49.863419 test_service_storage
test_native_acl_creation_when_elevated (test_service_storage.ServiceStorageTests.test_native_acl_creation_when_elevated) ... skipped 'Native ProgramData ACL provisioning requires an elevated administrator'
Ran 8 tests in 0.356s
OK (skipped=1)

test_t04_rules_and_config.log
2026-12-14T08:20:51.002581 test_t04_rules_and_config
Ran 12 tests in 0.258s
OK
T13 simulated hour expected=3180 actual=3179.794

test_t07_emergency_commands.log
2026-12-14T08:21:07.672100 test_t07_emergency_commands
2026-12-14 08:21:11,449 INFO Received WebSocket command id=1
2026-12-14 08:21:11,518 INFO Received WebSocket command id=2
2026-12-14 08:21:11,627 INFO Verified Policy v3 queued
2026-12-14 08:21:12,543 INFO Received WebSocket command id=3
Ran 3 tests in 6.017s
OK

test_t07_runtime.log
2026-12-14T08:21:04.592329 test_t07_runtime
test_ephemeral_udp_port_unavailable_for_tcp (test_t07_runtime.T07RuntimeTests.test_ephemeral_udp_port_unavailable_for_tcp) ... ok
test_listener_group_closes_and_releases_lab_port (test_t07_runtime.T07RuntimeTests.test_listener_group_closes_and_releases_lab_port) ... ok
test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes (test_t07_runtime.T07RuntimeTests.test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes) ... skipped 'Windows PowerShell execution policy blocks .ps1 files; no bypass enabled'
Ran 14 tests in 2.282s
OK (skipped=1)

test_tray_readiness.log
2026-12-14T08:20:51.914848 test_tray_readiness
Ran 14 tests in 0.719s
OK

test_ws_client.log
2026-12-14T08:21:02.454584 test_ws_client
Ran 15 tests in 1.587s
OK
T13 HTTPS/WSS mismatch rejected before headers; correct pin accepted

tray-loss.log
2026-12-14T08:21:16.283024 tray-loss
Tray fixture lost, expected stop (6,9]s actual=6.243s stopped=True
PASS

```

## Chốt kết quả chọn lọc ngày 14/12/2026

Bổ sung cho lượt yto0nlgg. Không cộng trùng 4 ca đã PASS trước đó. Kết quả mới nhất theo từng ca là 76 PASS, 0 FAIL, 1 SKIP trên 77. Quota 3600 giây PENDING. SCM Recovery, mất icon thật, ACL native và rollback adapter PENDING.

```text
pwsh.exe 7.7.0 RemoteSigned
powershell.exe Restricted
CheckTokenMembership Administrators=False TokenElevationType=3 TokenElevation=0
test_powershell_restore_preserves_dhcp_and_refuses_unowned_changes ... ok
test_native_acl_creation_when_elevated ... skipped 'Native ProgramData ACL provisioning requires an elevated administrator'
Ran 2 tests in 0.826s
OK (skipped=1)

test_windows_lease_apply_restore_and_watchdog_eof_are_mocked ... ok
test_failed_rollback_retains_backup_marker_and_closes_dns_listeners ... ok
test_dead_watchdog_prevents_windows_dns_apply ... ok
test_worker_start_failure_still_stops_started_worker_and_listener ... ok
Ran 4 tests in 0.722s
OK
```

SHA-256 chuẩn hóa LF của test runtime sau thay đổi thư mục tạm và shell cho bài mock.

```text
376c9387d28471bb72a65d2afac30d512b1e2819858ab0f2ed31fe17f490955c  tests/agent/test_t07_runtime.py
```


---

## Phụ lục 29/12/2026 · Dataset 210 Approved & Benchmark DNS T13

- ZIP: `OGK_Dataset_210_Approved.zip` (`5f325fa83e458a1f84d16036618154ce94e25c2f2aa7b880bce148089cef5ca7`)
- `data/classification/domains_classification.json`: `a6f05c354c676421198fd04fe67acfeb7a86c11e858bb570de353ea542a88f6b`
- `data/test_domains/test_domains_w2.json`: `1c4651e635a918e277cd0ba59c9c7c617f88894c79644dcda5653edd4a638534`
- Category counts: `{'giao_duc': 75, 'giai_tri': 40, 'mang_xa_hoi': 30, 'tro_choi': 30, 'khong_phu_hop': 10, 'chua_phan_loai': 25}`

### Host/Lab DNS-only Resolution (no HTTP/content access)

```text
Timestamp: 2026-12-29T05:19:35.564951+00:00
Public checked: 200 | RESOLVED: 200 | REVIEW: 0
Resolved via default host resolver: 200 | via 8.8.8.8 fallback: 0
Simulated RFC 2606 skipped (10): khongphuhop-sim-01..10.example.org
```

### T13 Wire Benchmark (mock upstream 192.0.2.1, 27-domain lab-only blacklist fixture)

```text
udp public=50/50 neutral=10/10
udp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
tcp public=50/50 neutral=10/10
tcp block=50/50 edu_allowed=20/20 boundary_safesearch=3/3
PASS
```

### RC1 DNS / SafeSearch / Submission Safety / UI / DNS-Related Regressions

```text
test_rc1_dns_and_safesearch.py: Ran 6 tests in 0.888s — OK
test_submission_safety.py:      Ran 6 tests in 0.003s — OK
test_tray_dashboard_dataset.py: All repo-structured Week 2 & Week 3 checks passed!
isolated_p0_p2_lab:             SUMMARY: 56/56 PASS (4.19s)
test_t04_rules_and_config:      Ran 12 tests in 0.263s — OK
test_rc2_tray_dns:              Ran 4 tests in 0.007s — OK
test_rc3_dns_tray_apps:         Ran 4 tests in 1.656s — OK
test_demo_hotfix_tray_and_dns:  Ran 2 tests in 0.653s — OK
test_urgent_demo_fix:           Ran 3 tests in 0.259s — OK
test_demo_hotfix_unblock_and_evidence: Ran 3 tests in 2.145s — OK
test_t07_runtime:               Ran 14 tests in 1.934s — FAILED (failures=1 pre-existing Tray 'lab-rule' text, skipped=1 PS policy)
```
