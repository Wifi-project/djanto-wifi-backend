from asgiref.sync import async_to_sync
from django import forms
from django.contrib import admin
from ninja.errors import HttpError

from app.gdms.models import Gdms,HotspotCustomization,Network,NetworkOwner
from app.gdms.services import create_gdms_service, normalize_mac


@admin.register(HotspotCustomization)
class HotspotCustomizationAdmin(admin.ModelAdmin):
    """C'est ici que l'équipe passe une demande à « appliquée » ou « refusée » (avec un motif)."""
    list_display = ("network", "title", "status", "requested_by", "created_at")
    list_filter = ("status",)
    search_fields = ("network__name", "title")
    raw_id_fields = ("network", "requested_by")

@admin.register(Network)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("slug", "name", )
    search_fields = ("name", "slug")



class GdmsAddForm(forms.ModelForm):
    """Ajoute la borne sur GWN Cloud puis en base, avec le même service que l'API."""

    class Meta:
        model = Gdms
        fields = ("network", "mac_address", "password", "description")
        help_texts = {
            "mac_address": "Format : 00:0B:82:AA:BB:CC",
            "password": "Mot de passe inscrit sur l'étiquette de la borne.",
        }

    def clean_network(self):
        network = self.cleaned_data["network"]
        if not network.network_id:
            raise forms.ValidationError("Ce réseau n'existe pas sur GWN Cloud (network_id manquant).")
        return network

    def clean_mac_address(self):
        mac = normalize_mac(self.cleaned_data["mac_address"])
        if not mac:
            raise forms.ValidationError("Adresse MAC invalide (format attendu : 00:0B:82:AA:BB:CC).")
        return mac

    def _post_clean(self):
        # Après toutes les validations (unicité comprise) : un refus de GWN s'affiche
        # dans le formulaire au lieu de provoquer une erreur 500.
        super()._post_clean()
        if self.errors:
            return
        data = self.cleaned_data
        try:
            self.instance = async_to_sync(create_gdms_service)(
                data={
                    "mac": data["mac_address"],
                    "password": data["password"],
                    "description": data.get("description"),
                },
                user=None,
                network=data["network"],
            )
        except HttpError as exc:
            self.add_error(None, str(exc))


@admin.register(Gdms)
class GdmsAdmin(admin.ModelAdmin):
    list_display = ("slug", "mac_address", "network__name", "is_online", "created_at")
    list_filter = ("is_online", "status")
    search_fields = ("mac_address", "network__name", "description")
    autocomplete_fields = ("network",)

    def get_form(self, request, obj=None, change=False, **kwargs):
        if obj is None:
            kwargs["form"] = GdmsAddForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fields(self, request, obj=None):
        return GdmsAddForm.Meta.fields if obj is None else super().get_fields(request, obj)

    def get_readonly_fields(self, request, obj=None):
        # Les modifier ici ne changerait rien sur GWN Cloud.
        return () if obj is None else ("network", "mac_address", "gdms_site_id", "device_add")

    def save_model(self, request, obj, form, change):
        # À l'ajout, le service a déjà enregistré la borne.
        if change:
            super().save_model(request, obj, form, change)


@admin.register(NetworkOwner)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("slug", "network__name","user__first_name","user__last_name" )
