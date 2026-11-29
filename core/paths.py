"""
core/paths.py - Résolution centralisée des chemins NovaDAW (ressources vs données utilisateur).

En mode développement (sources Python), tous les chemins restent identiques à la racine du projet.
En mode empaqueté (PyInstaller), les ressources en lecture seule proviennent du bundle
et les fichiers modifiables (configuration, presets utilisateur, enregistrements) utilisent
des emplacements accessibles en écriture dans le profil utilisateur.
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """Retourne True si l'application s'exécute depuis un exécutable empaqueté."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Retourne la racine contenant les ressources embarquées (assets, core/bin, presets d'usine)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(*parts: str) -> Path:
    """Retourne le chemin absolu d'une ressource en lecture seule embarquée avec NovaDAW."""
    return get_bundle_root().joinpath(*parts)


def get_user_data_dir() -> Path:
    """
    Retourne le répertoire racine pour les fichiers modifiables (settings.json, presets utilisateur).
    En mode développement, reste la racine du projet pour conserver le comportement historique.
    """
    if not is_frozen():
        return get_bundle_root()
    return Path.home() / ".novadaw"


def get_settings_file() -> Path:
    """Retourne le chemin du fichier settings.json."""
    return get_user_data_dir() / "settings.json"


def get_user_presets_dir() -> Path:
    """Retourne le dossier contenant les presets utilisateur modifiables."""
    return get_user_data_dir() / "presets"


def get_bundled_presets_dir() -> Path:
    """Retourne le dossier des presets d'usine embarqués."""
    return get_resource_path("presets")


def get_recordings_dir() -> Path:
    """Retourne le dossier de sauvegarde des prises audio enregistrées."""
    if not is_frozen():
        return get_bundle_root() / "recordings"
    documents_dir = Path.home() / "Documents"
    if documents_dir.is_dir():
        return documents_dir / "NovaDAW" / "Recordings"
    return get_user_data_dir() / "recordings"
