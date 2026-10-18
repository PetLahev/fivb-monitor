# stats/vis_client.py
from __future__ import annotations

import os
import time
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, List
from urllib.parse import quote

import requests
import xml.etree.ElementTree as ET
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

@dataclass
class VisConfig:
    base_url: str = "https://www.fivb.org/vis2009/XmlRequest.asmx"
    throttle_seconds: float = 1.2
    timeout_seconds: int = 60
    max_retries: int = 5
    user_agent: str = "fivb-stats-etl/1.0 (local)"

    @staticmethod
    def from_env() -> "VisConfig":
        return VisConfig(
            base_url=os.getenv("VIS_BASE", "https://www.fivb.org/vis2009/XmlRequest.asmx"),
            throttle_seconds=float(os.getenv("VIS_THROTTLE_SECONDS", "1.2")),
            timeout_seconds=int(os.getenv("VIS_TIMEOUT_SECONDS", "60")),
            max_retries=int(os.getenv("VIS_MAX_RETRIES", "5")),
            user_agent=os.getenv("VIS_USER_AGENT", "fivb-stats-etl/1.0 (local)"),
        )


class VisClient:
    def __init__(self, config: Optional[VisConfig] = None):
        self.config = config or VisConfig.from_env()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": self.config.user_agent})

    def _throttle(self):
        # a little it randomenness to avoid being too regular
        time.sleep(self.config.throttle_seconds + random.uniform(0.0, 0.35))

    def get_xml(self, xml_request: str) -> str:
        """
        Calls: {base_url}?Request=<URLENCODED xml_request>
        Returns response text (XML).
        """
        url = f"{self.config.base_url}?Request={quote(xml_request, safe='')}"
        last_err: Optional[Exception] = None

        for attempt in range(1, self.config.max_retries + 1):
            try:
                self._throttle()
                resp = self.session.get(url, timeout=self.config.timeout_seconds)
                resp.raise_for_status()
                return resp.text
            except Exception as e:
                last_err = e
                # backoff 2, 5, 15, 30, 30...
                backoff = [2, 5, 15, 30, 30][min(attempt - 1, 4)]
                time.sleep(backoff)

        raise RuntimeError(f"VIS request failed after retries ({self.config.max_retries}): {last_err}")

    @staticmethod
    def parse_elements_by_suffix(xml_text: str, suffix: str) -> List[ET.Element]:
        """
        Finds elements where tag ends with suffix (case-insensitive).
        Useful because VIS sometimes uses different namespaces / prefixes.
        """
        root = ET.fromstring(xml_text)
        suffix_l = suffix.lower()
        out: List[ET.Element] = []
        for el in root.iter():
            if el.tag.lower().endswith(suffix_l):
                out.append(el)
        return out

    @staticmethod
    def attr(el: ET.Element, name: str) -> Optional[str]:
        v = el.attrib.get(name)
        return v if v not in ("", None) else None
