"""Tests never use a search model that happens to be installed on this computer."""
import os

os.environ["AIKB_SEARCH_MODELS"] = os.devnull
