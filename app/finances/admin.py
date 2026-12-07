from django.contrib import admin

from app.finances.models import GainSysteme, Withdrawal


@admin.register(Withdrawal)
class WithdrawalAdmin(admin.ModelAdmin):
    list_display = ("reference", "network", "user", "amount", "commission_amount", "net_amount", "status", "requested_at")
    list_filter = ("status", "provider")
    search_fields = ("reference", "phone_number", "payout_id", "network__name", "user__email")
    readonly_fields = [f.name for f in Withdrawal._meta.fields]


@admin.register(GainSysteme)
class GainSystemeAdmin(admin.ModelAdmin):
    list_display = ("network", "withdrawal", "amount", "earned_at")
    readonly_fields = [f.name for f in GainSysteme._meta.fields]
