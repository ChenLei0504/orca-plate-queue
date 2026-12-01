// Exact legacy bridge mapping excerpt; trailing marker delimits extraction.
                    p.ams_mapping=mapping.dump();A rich;
                    for(size_t i=0;i<mapping.as_array().size();++i) {
                        auto slot=mapping.as_array()[i].as_int();
                        // Native SelectMachine leaves unused project filaments at 255/255.
                        // 255/0 explicitly means external spool. A sparse plate must not
                        // turn its unused prefix into external-spool selections.
                        bool used=!detail.as_array()[i].find("filamentType").as_string().empty();
                        rich.emplace_back(O{{"ams_id",slot<0?255.0:static_cast<double>(slot/4)},
                            {"slot_id",slot<0?(used?0.0:255.0):static_cast<double>(slot%4)}});
                    }
                    p.ams_mapping2=V(rich).dump();p.task_use_ams=use_ams.as_bool();
                    p.ams_mapping_info=detail.dump();
                    p.task_bed_leveling=false;
