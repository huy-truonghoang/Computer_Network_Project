class GracePeriod:
    def __init__(self, duration_seconds:int=60):
        self.duration_seconds=duration_seconds
        self.deadline:float|None=None
        self.state="active"
        self.remaining_seconds=0.0
    def update(self, quota_exhausted: bool, now: float)->None:
        # còn quota thì chưa ân hạn + xử lý cấp thêm\
        if not quota_exhausted:
            self.deadline=None
            self.state="active"
            self.remaining_seconds=0.0
            return
        # chỉ ân hạn khi kết thúc 1 lần quota vừa hết
        if self.deadline is None:
            self.deadline= now+ self.duration_seconds

        # Tính lại mỗi lần cập nhật, kể cả khi deadline đã được đặt.
        self.remaining_seconds = max(0.0, self.deadline - now)
        if self.remaining_seconds > 0:
            self.state = "grace"
        else:
            self.state = "blocked"
    def export_state(self, monotonic_now:float, unix_now:float, )->dict[str, float|None]:
        #lưu trữ lại các mốc Ân hạn để không bị cập lại liên tục
        if self.deadline is None:
            #chưa bắt đầu ân hạn thì chưa có mốc kết thúc
            return {
                "deadline_unix":None,
                "remaining_seconds":0.0
            }
        #tính mốc thời gian còn lại theo đồng hồ
        remaining_at_save=max(0.0, self.deadline-monotonic_now)
        #đổi deadline sang mốc thời gian có thể dùng sau khi khởi động lại
        deadline_unix=unix_now+(self.deadline- monotonic_now)
        return {
            "deadline_unix":deadline_unix,
            "remaining_seconds":remaining_at_save
        }
    def restore(self, saved_state:dict[str,float |None], quota_exhausted:bool, monotonic_now:float,  unix_now:float, ) ->None:
        #còn quota thì trở về trạng thái chưa cần ân hạn
        if not quota_exhausted:
            self.update(quota_exhausted=False, now=monotonic_now)
            return
        saved_deadline=saved_state.get("deadline_unix")
        saved_remaining= float(saved_state.get("remaining_seconds") or 0.0)

        #het quota nhưng không có deadline đã lưu thì không cấp thêm
        remaining=0.0
        if saved_deadline is not None:
            #không khôi phục nhiều hơn phần đã lưu
            remaining = max(0.0,
                            min(self.duration_seconds, saved_remaining, saved_deadline-unix_now))
        #chuyển thời gian còn lại về đồng hồ đang dùng trong agent mới
        self.deadline= monotonic_now+ remaining
        self.update(quota_exhausted=True, now=monotonic_now)