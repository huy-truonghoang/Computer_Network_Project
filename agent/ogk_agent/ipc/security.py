import win32api
import win32con
import win32security
import ntsecuritycon
import pywintypes
# Dùng chung cho phía cấp quyền và phía xin kết nối.
PIPE_CLIENT_ACCESS = (
    ntsecuritycon.FILE_GENERIC_READ
    | ntsecuritycon.FILE_GENERIC_WRITE
) & ~ntsecuritycon.FILE_APPEND_DATA


def close_owned_handle(handle) -> None:
    """Đóng một handle do mình sở hữu, chuyển quyền khỏi PyHANDLE trước."""
    if handle is None:
        return
    raw = detach_owned_handle(handle)
    if raw not in (0, -1):
        win32api.CloseHandle(raw)


def detach_owned_handle(handle) -> int:
    """Chuyển PyHANDLE hoặc handle số về int, thống nhất khác biệt type stubs."""
    detach = getattr(handle, "Detach", None)
    return int(detach() if detach is not None else handle)
def get_process_user_sid() -> str:
    # Mở thông tin tài khoản của tiến trình Python đang chạy.
    process_token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(),
        win32con.TOKEN_QUERY,
    )

    try:
        # TokenUser trả SID tài khoản và thuộc tính đi kèm.
        user_sid, _attributes = win32security.GetTokenInformation(
            process_token,
            win32security.TokenUser,
        )

        # Đổi đối tượng SID thành chuỗi để hiển thị/cấu hình.
        return win32security.ConvertSidToStringSid(user_sid)
    finally:
        # Đóng handle token sau khi đọc thông tin tài khoản.
        close_owned_handle(process_token)

def build_pipe_security(allowed_user_sid: str, server_user_sid: str | None = None):
    # Kiểm tra và chuẩn hóa chuỗi SID trước khi đưa vào cấu hình.
    sid = win32security.ConvertStringSidToSid(allowed_user_sid)
    sid_text = win32security.ConvertSidToStringSid(sid)

    # Gom quyền đọc/ghi, bỏ quyền tạo thêm instance Pipe.
    client_rights = PIPE_CLIENT_ACCESS

    # SDDL là dạng chuỗi mô tả danh sách quyền Windows.
    sddl = (
        "D:P"
        "(A;;GA;;;SY)"
        "(A;;GA;;;BA)"
        f"(A;;0x{client_rights:x};;;{sid_text})"
    )
    # Server cần quyền tạo instance kế tiếp. Service SYSTEM đã có mục SY.
    # Khi debug cùng tài khoản, ACL không thể tách hai process cùng SID.
    if server_user_sid is not None:
        server_sid = win32security.ConvertSidToStringSid(
            win32security.ConvertStringSidToSid(server_user_sid)
        )
        if server_sid not in ("S-1-5-18", "S-1-5-32-544"):
            sddl += f"(A;;GA;;;{server_sid})"

    descriptor = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            sddl,
            win32security.SDDL_REVISION_1,
        )
    )

    # Đóng gói để truyền vào API tạo Pipe ở bước sau.
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    attributes.bInheritHandle = False
    return attributes
if __name__ == "__main__":
    sid = get_process_user_sid()
    attributes = build_pipe_security(sid)
    dacl = attributes.SECURITY_DESCRIPTOR.GetSecurityDescriptorDacl()

    print("SID:", sid)
    print("Số mục quyền:", dacl.GetAceCount())
