"""Acceso a los módulos de Directivas y Georreferenciación.

Misma regla que el login del admin: entran todos, salvo los supervisores que no son superusuarios.
settings.ACCESO_DIRECTIVAS suma excepciones (usuario o RUT) para supervisores puntuales.
"""
import re

from django.conf import settings
from rest_framework.permissions import BasePermission


def _rut(valor):
    return re.sub(r"[^0-9K]", "", str(valor or "").upper())


def tiene_acceso_directivas(usuario):
    if not usuario or not usuario.is_authenticated or not usuario.is_active:
        return False
    cargo = str(getattr(getattr(usuario, "cargo", None), "nombre", "") or "").strip().lower()
    if cargo != "supervisor" or usuario.is_superuser:
        return True
    permitidos = getattr(settings, "ACCESO_DIRECTIVAS", [])
    usernames = {p.lower() for p in permitidos}
    ruts = {_rut(p) for p in permitidos if _rut(p)}
    return usuario.username.lower() in usernames or _rut(usuario.rut) in ruts


class AccesoDirectivas(BasePermission):
    message = "No tienes acceso a Directivas ni Georreferenciación."

    def has_permission(self, request, view):
        return tiene_acceso_directivas(request.user)
