from datetime import date
class TimeCounter:
    def __init__(self, weekday_seconds:int, weekend_seconds:int, start_day:date):
        if weekday_seconds < 0 or weekend_seconds <0:
            raise ValueError("Quota must not be negative")
        self.weekday_seconds = weekday_seconds
        self.weekend_seconds=weekend_seconds
        self.daily_quota_overrides = {}
        self.current_day=start_day
        self.bonus_seconds = 0.0

        self.quota_seconds: float = self.quota_for_day(start_day)
        self.used_seconds = 0.0

    def _refresh_quota(self) -> None:
        total = self.quota_for_day(self.current_day) + self.bonus_seconds
        self.quota_seconds = int(total) if isinstance(total, float) and total.is_integer() else total

    def update(self, elapsed_seconds:float, active:bool):
        # hàm này nhận thông tin bao nhiêu giây vừa trôi qua
        # active là có đang tính vô sử dụng máy không
        if elapsed_seconds < 0:
            raise ValueError("elapsed_seconds must be not negative")
        if active:
            self.used_seconds += elapsed_seconds
    def quota_for_day(self, day:date)->int:
        if day.isoformat() in self.daily_quota_overrides:
            return self.daily_quota_overrides[day.isoformat()] * 60
        if day.weekday()>=5: 
            return self.weekend_seconds
        return self.weekday_seconds
    def advance_day(self, day:date)->bool:
        #cùng ngày thì giữ nguyên bộ đếm và ngày lùi về trước cũng không được cấp lại quota
        if day <= self.current_day: return False
        # new day -> choose new quota and start recaculate
        self.current_day=day
        self.bonus_seconds = 0.0
        self._refresh_quota()
        self.used_seconds=0.0
        return True
    def restore(self, saved_day: date, used_seconds: float, *, bonus_seconds: float = 0.0) -> None:
        # Dữ liệu thuộc ngày cũ thì giữ ngân sách mới của hôm nay.
        if saved_day < self.current_day:
            return

        if used_seconds < 0:
            raise ValueError("Saved usage must not be negative")
        if bonus_seconds < 0:
            raise ValueError("Saved bonus must not be negative")

        # Phục hồi vào object Counter trong RAM, không ghi database ở đây.
        self.current_day = saved_day
        self.bonus_seconds = float(bonus_seconds)
        self._refresh_quota()
        self.used_seconds = used_seconds
    def configure_overrides(self, raw):
        from contracts.daily_quota import validate_overrides
        self.daily_quota_overrides = validate_overrides(raw)
        self._refresh_quota()

    def set_quota(self, weekday_seconds:int, weekend_seconds:int)->None:
        #kiểm tra trước khi change
        if weekday_seconds <0 or weekend_seconds<0:
            raise ValueError("Quota must not be negative")
        self.weekend_seconds=weekend_seconds
        self.weekday_seconds=weekday_seconds

        # chọn lại ngân sách cho ngày đang theo dõi
        self._refresh_quota()
    def set_bonus_seconds(self, day: date, bonus_seconds: float) -> None:
        """Apply today's emergency bonus seconds without altering used_seconds."""
        if bonus_seconds < 0:
            raise ValueError("Bonus seconds must not be negative")
        if day != self.current_day:
            return
        self.bonus_seconds = float(bonus_seconds)
        self._refresh_quota()
    @property
    def remaining_seconds(self)->float:
        return max(0.0, self.quota_seconds - self.used_seconds)
    @property
    def exhausted(self)->bool:
        return self.remaining_seconds <=0




