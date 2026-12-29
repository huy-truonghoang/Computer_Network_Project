from datetime import datetime
class WeeklySchedule:
    def __init__(self, slots:list[list[bool]]):
        # kiểm tra hợp lệ điều kiện + kiểu dữ liệu true/false
        if len(slots) != 7 or any(len(day) != 48 for day in slots):
            raise ValueError("Schedule must contain 7 days x 48 slots")
        if any(type(value) is not bool for day in slots for value in day):
            raise ValueError("Schedule slots must be True or False")

        self.slots = slots

    def is_allowed(self, moment: datetime) -> bool:
        # Thứ Hai = 0, ... Chủ nhật = 6; mỗi giờ có hai ô nửa giờ.
        day_index = moment.weekday()
        slot_index = moment.hour * 2 + moment.minute // 30
        return self.slots[day_index][slot_index]


