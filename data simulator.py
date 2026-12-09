import os
import random
import time
from pathlib import Path

import requests

# Server address and the shared ingestion key. Both can come from the
# environment or from .env.local / .env next to this script.
try:
    from dotenv import load_dotenv
    _here = Path(__file__).resolve().parent
    load_dotenv(_here / ".env.local")
    load_dotenv(_here / ".env")
except ImportError:
    pass
SERVER_URL = os.environ.get("SIMULATOR_SERVER_URL", "http://10.61.1.89:5000").rstrip("/")
INGEST_TOKEN = os.environ.get("BINWISE_INGEST_TOKEN", "")
if not INGEST_TOKEN:
    print("Warning: BINWISE_INGEST_TOKEN is not set; the server will reject the data.")


update_interval = 29 #amout of second needed for next iteration
avg_bin_increase = 20 # the average amount of waste that is slighty randomized afterwards
bin_count = 7 # amount of bins generated
simulation = True # controlling variable telling if the loop shoud continue
bins = {}
locations = ["city_center","densly_populated","suburbs","outskirts"]
iterations = 6
day_effect_dict = {
    0:1,
    1:1,
    2:1,
    3:1,
    4:2,
    5:2,
    6:1
    }

location_intensity = {
    "city_center":10,
    "densly_populated":7,
    "suburbs":4,
    "outskirts":1
    }

day_counter = 0
week = 1
date = {"week":week,
        "day":day_counter
    }
fullness_state = {
    0:"empty",
    1:"good",    
    70:"near_full",
    100:"full"
    }

days = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"]

def create_bins(): # function to create all the bins 
    for bin_ in range(bin_count):
        dumpster = {}
        dumpster["fill_level"] = 0
        dumpster["full"] = "empty"
        dumpster["x"] = random.randint(-50,50)
        dumpster["y"] = random.randint(-50,50)
        dumpster["location"] = assign_location()
        dumpster["last_collection"] = ""
        dumpster["last_collection_time"] = ""
        dumpster["status"] = 1 if random.randint(0,100) > 0 else 0
        bins[bin_ + 1] = dumpster
    bins["date"] = date 

    
def waste_change(unit): # this function creates the randomized amount of waste added every day
    day_effect = day_effect_dict[day_counter]  # how the day effects how much the waste change increases
    
    change_fill_var = location_intensity.get(unit.get("location")) * day_effect
    
    fill_var = random.randint(-3+change_fill_var,3+change_fill_var)
    fill_level_add_value = avg_bin_increase + fill_var
    return fill_level_add_value

def assign_location(): # picks a random location from the list of locations
    return random.choice(locations)        

def update_bins():
    
    for key, unit in bins.items():
        if key == "date":
            continue
        elif unit["status"] == 0:
            continue
        else:
            if unit["fill_level"] < 100:
                unit["fill_level"] += waste_change(unit)
                    
                if unit["fill_level"] > 100:
                        unit["fill_level"] = 100

                for x in fullness_state.keys():
                    index = list(fullness_state.keys()).index(x)

                    if x == unit["fill_level"]:
                        unit["full"] = list(fullness_state.values())[index]
                        break
                            
                    if x < unit["fill_level"]:
                        continue
                            
                    unit["full"] = list(fullness_state.values())[index-1]
                    break

            elif unit["fill_level"] == 100:
                    hour = random.randint(8,17)
                    minute = random.randint(0,59)
                    unit["fill_level"] = 0
                    unit["full"] = fullness_state.get(0)
                    unit["last_collection"] = bins["date"].copy()
                    unit["last_collection_time"] = hour,minute
            else:
                continue


        
def loop():
    global day_counter
    global week
    
    for i in range(iterations):
        update_bins()
        print("xxxxxxxxx")
        print_dict()
        day_counter += 1

        if day_counter >= 7:
            day_counter = 0
            week += 1
        date["week"] = week
        date["day"] = day_counter
        
        time.sleep(update_interval)

        response = requests.post(
            SERVER_URL + "/api/send",
            json=bins,
            headers={"Authorization": "Bearer " + INGEST_TOKEN},
            timeout=10
        )
        if not response.ok:
            print("Server rejected the data:", response.status_code, response.text)

      
        
        

def print_dict():
    for id_,element in bins.items():
        print(id_,element)
        print("--------------------")
    print(day_counter)
create_bins()
loop()
    
    
