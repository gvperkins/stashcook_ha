"""Data coordinator: Stashcook planner + recipe detail, merged with the meal-plan calendar."""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import parser
from .api import StashcookApiError, StashcookAuthError, StashcookClient
from .images import SourceImages
from .const import (
    APP_RECIPE_URL,
    CONF_CALENDAR,
    CONF_REFRESH_TOKEN,
    CONF_SOURCES_ENTITY,
    DEFAULT_SOURCES_ENTITY,
    LIBRARY_CACHE_HOURS,
    PHOTO_SOURCES_FILE,
    CONF_UPDATE_INTERVAL,
    DAYS_AHEAD,
    DAYS_BACK,
    DEFAULT_CALENDAR,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    RECIPE_CACHE_HOURS,
    SLOTS,
    TAG_SLOTS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)


def _opt(entry: ConfigEntry, key: str, default: Any) -> Any:
    if key in entry.options:
        return entry.options[key]
    return entry.data.get(key, default)


class StashcookCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches the planner for Monday of this week + 13 days."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        self.client = StashcookClient(hass, entry.data[CONF_REFRESH_TOKEN], self._token_rotated)
        self.calendar_entity: str = _opt(entry, CONF_CALENDAR, DEFAULT_CALENDAR) or ""
        self._recipes: dict[str, tuple[datetime, dict[str, Any]]] = {}
        self._library: tuple[datetime, list[tuple[str, str]]] | None = None
        self._user_id: int | str | None = None
        self._images = SourceImages(hass)
        self._sources_cache: tuple[float, dict[str, str]] | None = None
        self._sources: dict[str, str] = {}
        self.sources_entity: str = _opt(entry, CONF_SOURCES_ENTITY, DEFAULT_SOURCES_ENTITY) or ""
        minutes = int(_opt(entry, CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=minutes),
        )

    def _token_rotated(self, token: str) -> None:
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_REFRESH_TOKEN: token}
        )

    async def _recipe(self, recipe_id: str) -> dict[str, Any] | None:
        now = dt_util.utcnow()
        cached = self._recipes.get(recipe_id)
        if cached and now - cached[0] < timedelta(hours=RECIPE_CACHE_HOURS):
            return cached[1]
        try:
            data = await self.client.async_get_recipe(recipe_id)
        except StashcookApiError as err:
            _LOGGER.warning("Could not fetch Stashcook recipe %s: %s", recipe_id, err)
            return cached[1] if cached else None
        self._recipes[recipe_id] = (now, data)
        return data

    async def _load_photo_sources(self) -> dict[str, str]:
        """The optional {dish name: recipe page} map in the config folder, re-read when it changes."""
        path = self.hass.config.path(PHOTO_SOURCES_FILE)

        def _read() -> tuple[float, dict[str, str]] | None:
            if not os.path.exists(path):
                return None
            mtime = os.path.getmtime(path)
            if self._sources_cache and self._sources_cache[0] == mtime:
                return self._sources_cache
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return mtime, {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v.startswith("http")}

        try:
            self._sources_cache = await self.hass.async_add_executor_job(_read)
        except (OSError, ValueError) as err:
            _LOGGER.warning("Could not read %s: %s", path, err)
        return self._sources_cache[1] if self._sources_cache else {}

    def _source_for(self, name: str | None, *, exact_only: bool = False) -> str | None:
        """Recipe page for a dish name from the photo sources map: exact name first, then closest."""
        if not name or not self._sources:
            return None
        lowered = {k.lower(): v for k, v in self._sources.items()}
        if name.strip().lower() in lowered:
            return lowered[name.strip().lower()]
        if exact_only:
            return None
        keys = list(self._sources)
        idx = parser.best_name_match(keys, name)
        return self._sources[keys[idx]] if idx is not None else None

    async def _school_photos(self, school: dict[str, Any]) -> dict[str, Any]:
        out = dict(school)
        for key in ("main", "alt"):
            page = self._source_for(school.get(key))
            found = await self._images.image_for(page) if page else None
            out[f"{key}_image"] = found["url"] if found else None
            out[f"{key}_credit"] = found["credit"] if found else None
        return out

    async def _library_match(self, name: str | None) -> str | None:
        """Id of our own Stashcook recipe that matches a dish name, if any."""
        if not name:
            return None
        now = dt_util.utcnow()
        if not self._library or now - self._library[0] > timedelta(hours=LIBRARY_CACHE_HOURS):
            try:
                if self._user_id is None:
                    self._user_id = (await self.client.async_get_profile()).get("id")
                recipes = await self.client.async_get_library(self._user_id) if self._user_id else []
                self._library = (now, [(r.get("name") or "", r.get("id")) for r in recipes if r.get("id")])
            except StashcookApiError as err:
                _LOGGER.warning("Could not read the Stashcook recipe library: %s", err)
                if not self._library:
                    return None
        names = [n for n, _ in self._library[1]]
        idx = parser.best_name_match(names, name)
        return self._library[1][idx][1] if idx is not None else None

    def _card_source(self, cards: list[str], title: str) -> str | None:
        """Source URL of Diane's recipe card for this meal, from the sources entity."""
        state = self.hass.states.get(self.sources_entity) if self.sources_entity else None
        known = (state.attributes.get("cards") if state else None) or []
        known = [c for c in known if isinstance(c, dict) and c.get("source_url")]
        if not known:
            return None
        names = [c.get("title") or "" for c in known]
        for wanted in [*cards, title]:
            idx = parser.best_name_match(names, wanted)
            if idx is not None:
                return known[idx]["source_url"]
        return None

    async def _calendar_events(self, start: date, end: date) -> list[dict[str, Any]]:
        if not self.calendar_entity or self.hass.states.get(self.calendar_entity) is None:
            return []
        try:
            resp = await self.hass.services.async_call(
                "calendar",
                "get_events",
                {
                    "start_date_time": f"{start.isoformat()} 00:00:00",
                    "end_date_time": f"{end.isoformat()} 00:00:00",
                },
                target={"entity_id": self.calendar_entity},
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - the calendar is optional enrichment
            _LOGGER.warning("Could not read %s: %s", self.calendar_entity, err)
            return []
        return (resp or {}).get(self.calendar_entity, {}).get("events", [])

    async def _async_update_data(self) -> dict[str, Any]:
        today = dt_util.now().date()
        monday = today - timedelta(days=today.weekday())
        start = monday - timedelta(days=DAYS_BACK)
        end = monday + timedelta(days=DAYS_AHEAD - 1)
        try:
            meals = await self.client.async_get_meals(start.isoformat(), end.isoformat())
        except StashcookAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        self._sources = await self._load_photo_sources()
        events = await self._calendar_events(start, end + timedelta(days=1))
        cal: dict[tuple[str, str], dict[str, Any]] = {}
        school: dict[str, dict[str, Any]] = {}
        for ev in events:
            if parsed_school := parser.parse_school_dinner(ev.get("summary", ""), ev.get("description")):
                school.setdefault(str(ev.get("start", ""))[:10], parsed_school)
                continue
            found = parser.slot_for_title(ev.get("summary", ""))
            if not found:
                continue
            slot, title = found
            day = str(ev.get("start", ""))[:10]
            cal.setdefault((day, slot), {"title": title, "description": ev.get("description") or ""})

        planner: dict[tuple[str, str], dict[str, Any]] = {}
        for meal in sorted(meals, key=lambda m: (m.get("date", ""), m.get("order", 0))):
            slot = next((TAG_SLOTS[t] for t in meal.get("tags", []) if t in TAG_SLOTS), None)
            if slot is None:
                slot = "dinner" if meal.get("order", 0) == 0 else "lunch"
            planner.setdefault((meal.get("date", "")[:10], slot), meal)

        days: list[dict[str, Any]] = []
        for offset in range(DAYS_BACK + DAYS_AHEAD):
            day = start + timedelta(days=offset)
            iso = day.isoformat()
            slots: dict[str, Any] = {}
            for slot in SLOTS:
                meal = await self._build_meal(iso, slot, planner.get((iso, slot)), cal.get((iso, slot)))
                if meal:
                    slots[slot] = meal
            entry: dict[str, Any] = {"date": iso, "weekday": day.strftime("%a"), "meals": slots}
            if iso in school:
                entry["school"] = await self._school_photos(school[iso])
            days.append(entry)

        # Every day carries its own prep lines, so a dashboard can show any day.
        for day in days:
            day["prep"] = self._prep_lines(days, date.fromisoformat(day["date"]))

        return {
            "today": today.isoformat(),
            "start": start.isoformat(),
            "monday": monday.isoformat(),
            "days": days,
            "prep": self._prep_lines(days, today),
        }

    async def _build_meal(
        self,
        iso: str,
        slot: str,
        planned: dict[str, Any] | None,
        event: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not planned and not event:
            return None
        parsed = parser.parse_description(event["description"] if event else None)
        recipe_id = (planned or {}).get("recipeId")
        recipe = await self._recipe(recipe_id) if recipe_id else None

        title = (
            (recipe or {}).get("name")
            or (planned or {}).get("noteText")
            or (event or {}).get("title")
            or "Meal planned"
        )

        # A note-only meal may still be one of our Stashcook recipes ("Stashcook: X" in
        # Diane's text, or the dish name itself): use that recipe for photo, times and links.
        library_match = False
        if not recipe:
            match_id = await self._library_match(parsed.get("stashcook_name") or title)
            if match_id:
                recipe_id = match_id
                recipe = await self._recipe(match_id)
                library_match = recipe is not None
        # Diane's calendar text wins (it reflects what was actually bought);
        # the Stashcook recipe fills any gaps.
        ingredients = parsed["ingredients"]
        method = parsed["method"]
        intro = parsed["intro"]
        if not method and not ingredients and intro:
            method, intro = parser.split_steps(" ".join(intro)), []
        if recipe:
            if not ingredients:
                ingredients = [
                    {"text": i.get("text", ""), "header": False}
                    for i in recipe.get("ingredients") or []
                    if i.get("text")
                ]
            if not method:
                method = [m.get("text", "") for m in recipe.get("method") or [] if m.get("text")]

        images = (recipe or {}).get("images") or []
        image = images[0] if images else {}
        source = dict((recipe or {}).get("source") or {})
        if not source.get("url"):
            source_url = parsed.get("source_url") or self._card_source(parsed.get("cards") or [], title)
            if source_url:
                source = {"url": source_url, "name": (urlparse(source_url).hostname or "").removeprefix("www.")}

        # No Stashcook photo: take the main photo from the recipe's source page.
        image_url = image.get("medium") or image.get("large")
        image_large = image.get("large") or image.get("medium")
        image_source, image_credit = ("stashcook" if image_url else None), None
        photo_page = source.get("url") or self._source_for(title, exact_only=True)
        if not image_url and photo_page:
            found = await self._images.image_for(photo_page)
            if found:
                image_url = image_large = found["url"]
                image_source, image_credit = "web", found["credit"]

        headline = parsed["headline"]
        badge = parser.badge_for(headline, title)
        note = headline
        if headline and badge and " - " in headline and headline.lower().startswith(badge.lower()):
            note = headline.split(" - ", 1)[1]

        return {
            "key": f"{iso}|{slot}",
            "date": iso,
            "slot": slot,
            "title": title,
            "source": "stashcook" if recipe else "calendar",
            "planned": planned is not None,
            "recipe_id": recipe_id,
            "url": APP_RECIPE_URL.format(id=recipe_id) if recipe_id else None,
            "library_match": library_match,
            "image": image_url,
            "image_large": image_large,
            "image_source": image_source,
            "image_credit": image_credit,
            "cards": parsed.get("cards") or [],
            "prep_minutes": (recipe or {}).get("prepTimeMinutes"),
            "cook_minutes": (recipe or {}).get("cookTimeMinutes"),
            "total_minutes": (recipe or {}).get("totalTimeMinutes") or parser.minutes_from(headline),
            "servings": (recipe or {}).get("servings"),
            "source_name": source.get("name"),
            "source_url": source.get("url"),
            "headline": headline,
            "badge": badge,
            "note": note,
            "intro": intro,
            "ingredients": ingredients,
            "method": method,
            "extras": parsed["extras"],
            "split": parser.lunch_split(title, parsed["extras"]) if slot == "lunch" else None,
            "has_calendar": event is not None,
        }

    @staticmethod
    def _prep_lines(days: list[dict[str, Any]], today: date) -> list[str]:
        by_date = {d["date"]: d["meals"] for d in days}
        todays = by_date.get(today.isoformat(), {})
        tomorrows = by_date.get((today + timedelta(days=1)).isoformat(), {})
        lines: list[str] = []
        prep = todays.get("lunch_prep")
        if prep:
            extra = f" ({prep['headline']})" if prep.get("headline") else ""
            lines.append(f"Lunch prep today: {prep['title']}{extra}")
        for meal in todays.values():
            lines += parser.prep_lines_for({"extras": meal.get("extras", [])}, tomorrow=False)
        for meal in tomorrows.values():
            lines += parser.prep_lines_for({"extras": meal.get("extras", [])}, tomorrow=True)
        out: list[str] = []
        for line in lines:
            if line not in out:
                out.append(line)
        return out
