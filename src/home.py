"""Data folder shared by all scripts: STELA_HOME if set, else the repository root (when the scripts sit in src/), else the script folder."""
import os
_here = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get('STELA_HOME') or (os.path.dirname(_here) if os.path.basename(_here) == 'src' else _here)
